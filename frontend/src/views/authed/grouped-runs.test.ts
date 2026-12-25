import {
  trackInputModality,
  resetInputModalityForTests,
} from '../../utils/input-modality';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import {
  type ConsoleRunsPage,
  defaultRunsState,
  runFilters,
} from './grouped-runs';
import type { WorkSelectionRequest } from '../../run-groups-api';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type { FlowExecutionsView } from './flow-executions-view';
import './flow-executions-view';

const AS_OF = '2026-01-30T12:00:00Z';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const group = (key: string, label: string, runs: number, failed: number) => ({
  key,
  label,
  runs,
  failed,
  affected_flows: 1,
  latest: {
    id: 'run-' + key,
    flow_id: key,
    flow_name: label,
    subject: 'Synthetic subject',
    subject_url: 'https://example.com/pull/1',
    start_time: '2026-01-30T11:58:00Z',
  },
  estimated_cost_usd: 1.5,
  priced_runs: runs,
});

const run = (i: number) => ({
  id: 'run-' + i,
  flow_id: 'flow-a',
  flow_name: 'Review every pull request',
  status: 'SUCCEEDED',
  outcome: 'succeeded',
  failure_category: null,
  cause_label: 'No failure',
  start_time: '2026-01-30T11:00:00Z',
  end_time: '2026-01-30T11:01:00Z',
  subject: 'Subject ' + i,
  subject_url: 'https://example.com/pull/' + i,
  estimated_cost_usd: 0.04,
  runner_name: null,
  can_stop: false,
  can_retry: true,
});

describe('Runs grouped behind the personal switch', () => {
  let cache: ConsoleReadCache;
  let calls: URL[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      scope: 'account',
      account: 'one',
      accessRevision: '1',
    });
    calls = [];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      calls.push(url);
      const path = url.pathname;
      if (path.endsWith('/runs/count'))
        return json({
          matched: 412,
          total: 412,
          groups: { flow: 2, outcome: 3, cause: 2 },
        });
      if (/\/runs\/groups\/[^/]+\/[^/]+\/count$/.test(path))
        return json({ matched: 254 });
      if (/\/runs\/groups\/[^/]+\/[^/]+\/runs$/.test(path)) {
        const start = Number(url.searchParams.get('cursor') ?? 0);
        const items = Array.from({ length: 50 }, (_, i) => run(start + i));
        return json({
          items,
          next_cursor: start + 50 < 254 ? String(start + 50) : null,
        });
      }
      if (path.endsWith('/runs/groups'))
        return json({
          as_of: AS_OF,
          items: [
            group('flow-a', 'Review every pull request', 254, 12),
            group('flow-b', 'CI triage', 158, 8),
          ],
          next_cursor: null,
        });
      return json([]);
    });
  });

  afterEach(() => {
    sinon.restore();
    cache.dispose();
    setConsoleSession(null);
    localStorage.clear();
    invalidateApiCaches();
    // The page mirrors its tab and filters into the address; start clean.
    history.replaceState(history.state, '', location.pathname);
  });

  const mount = (enabled: boolean, permissions: string[] | null = null) => {
    const session = { enabled, cache, permissions, transitioned: true };
    if (!cache.disposed) setConsoleSession(session);
    return fixture<FlowExecutionsView>(
      html`<flow-executions-view
        .consoleSession=${session}
      ></flow-executions-view>`
    );
  };

  const page = (view: FlowExecutionsView): HTMLElement | null =>
    view.shadowRoot!.querySelector('console-runs-page');

  describe('All runs', () => {
    /** Runs of two flows, newest first, one minute apart. */
    const listed = (i: number) => ({
      id: 'run-' + i,
      flow_id: i % 2 ? 'flow-b' : 'flow-a',
      flow_name: i % 2 ? 'CI triage' : 'Review every pull request',
      status: i === 1 ? 'FAILED' : i === 0 ? 'RUNNING' : 'SUCCEEDED',
      failure_category: i === 1 ? 'agent_error' : null,
      start_time: new Date(
        Date.UTC(2026, 0, 30, 12) - i * 60_000
      ).toISOString(),
      end_time:
        i === 0
          ? null
          : new Date(
              Date.UTC(2026, 0, 30, 12) - i * 60_000 + (i % 7) * 1000 + 1000
            ).toISOString(),
      trigger_subject: 'Subject ' + i,
      trigger_subject_url: i === 2 ? 'javascript:alert(1)' : null,
      tool_calls_count: i,
      token_usage: { total_tokens: 1000 + i, prompt_tokens: 900 },
      estimated_cost: 0.5,
      model_alias: 'example-model',
      retry_kind: 'ordinary',
    });
    const TOTAL = 120;
    let status = 200;

    beforeEach(() => {
      status = 200;
      const stub = window.fetch as sinon.SinonStub;
      stub
        .withArgs(sinon.match(/\/flows\/executions(\?|$)/))
        .callsFake(async (input: RequestInfo | URL) => {
          const url = new URL(String(input), location.origin);
          calls.push(url);
          if (status !== 200) return json({ detail: 'x' }, status);
          const headers = {
            'Content-Type': 'application/json',
            'X-Total-Count': String(TOTAL),
          };
          if (url.searchParams.get('part') === 'count')
            return new Response('[]', { headers });
          const skip = Number(url.searchParams.get('skip') ?? 0);
          const limit = Number(url.searchParams.get('limit'));
          const rows = Array.from(
            { length: Math.min(limit, TOTAL - skip) },
            (_, i) => listed(skip + i)
          );
          return new Response(JSON.stringify(rows), { headers });
        });
    });

    const open = async (
      search = '?group=all',
      permissions: string[] | null = null
    ) => {
      history.replaceState(null, '', location.pathname + search);
      const view = await mount(true, permissions);
      await waitUntil(() => Boolean(page(view)));
      return page(view)! as ConsoleRunsPage;
    };
    const root = (el: HTMLElement) => el.shadowRoot!;
    const shown = (el: HTMLElement) =>
      (root(el).textContent ?? '').replace(/\s+/g, ' ');
    const subjects = (el: HTMLElement) =>
      [...root(el).querySelectorAll('[data-window^="run-"]')].map((row) =>
        row.getAttribute('data-window')
      );
    const lists = () =>
      calls.filter(
        (url) =>
          url.pathname.endsWith('/flows/executions') &&
          url.searchParams.get('part') === 'page'
      );

    it('lists runs of every flow in order, without reading groups', async () => {
      await setViewport({ width: 1440, height: 900 });
      const el = await open();
      await waitUntil(() => subjects(el).length > 2);
      expect(subjects(el).slice(0, 3)).to.deep.equal([
        'run-0',
        'run-1',
        'run-2',
      ]);
      for (const part of [
        'Review every pull request',
        'CI triage',
        'Subject 1',
        'example-model',
        'Newest first · 50 of 120 runs',
      ])
        expect(shown(el)).to.include(part);
      const heads = [...root(el).querySelectorAll('th')].map((th) =>
        th.textContent!.trim()
      );
      for (const head of [
        'Subject',
        'Status',
        'Started',
        'Duration',
        'Model',
        'Tools',
        'Tokens',
        '$ est.',
      ])
        expect(heads.some((text) => text.startsWith(head))).to.equal(true);
      expect(
        calls.some((url) => url.pathname.includes('/runs/groups'))
      ).to.equal(false);
      expect(lists()[0].searchParams.get('limit')).to.equal('51');
      // A link that is not http(s) never reaches the page.
      expect(Boolean(root(el).querySelector('a[href^="javascript"]'))).to.equal(
        false
      );
    });

    it('reaches All runs from the tabs with the keyboard and keeps it in the address', async () => {
      const el = await open('');
      await waitUntil(() => Boolean(root(el).querySelector('[data-group]')));
      const first = root(el).querySelector<HTMLElement>('[role=tab]')!;
      first.focus();
      await sendKeys({ press: 'ArrowLeft' });
      await waitUntil(() => subjects(el).length > 0);
      expect(new URLSearchParams(location.search).get('group')).to.equal('all');
      expect(root(el).activeElement!.textContent!.trim()).to.equal('All runs');
      // Back to the groups: a new snapshot from the server, not a local one.
      await sendKeys({ press: 'ArrowLeft' });
      await waitUntil(() =>
        calls.some(
          (url) =>
            url.pathname.endsWith('/runs/groups') &&
            url.searchParams.get('by') === 'cause' &&
            !url.searchParams.get('as_of')
        )
      );
    });

    it('sends status, flow, text and range to the list read', async () => {
      const el = await open(
        '?group=all&status=failed&flow_id=flow-b&q=Subject&range=24h&skipped=hidden'
      );
      await waitUntil(() => subjects(el).length > 0);
      const sent = lists()[0].searchParams;
      expect(sent.getAll('status')).to.include.members(['FAILED', 'TIMEOUT']);
      expect(sent.get('flow_id')).to.equal('flow-b');
      expect(sent.get('search')).to.equal('Subject');
      const age = Date.now() - Date.parse(sent.get('started_after')!);
      expect(Math.round(age / 36e5)).to.equal(24);
      expect(sent.getAll('exclude_status')).to.deep.equal(['SKIPPED']);
    });

    it('says which filters it cannot apply instead of ignoring them', async () => {
      const el = await open('?group=all&runner_id=runner-1&tracker_id=t-1');
      await waitUntil(() => subjects(el).length > 0);
      expect(shown(el)).to.include(
        'All runs cannot be filtered by runner or tracker'
      );
      expect(el.viewState.runner).to.equal('');
      expect(shown(el)).not.to.include('One runner');
    });

    it('keeps each run on one line at 1440', async () => {
      await setViewport({ width: 1440, height: 900 });
      const el = await open();
      await waitUntil(() => subjects(el).length > 0);
      const row = root(el).querySelector('[data-window="run-0"] tr')!;
      const links = [...row.querySelectorAll('.run-tools a, .run-tools button')]
        .map((node) => node.getBoundingClientRect())
        .filter((box) => box.height);
      const middles = links.map((box) => Math.round(box.top + box.height / 2));
      expect(Math.max(...middles) - Math.min(...middles)).to.be.below(3);
      expect(row.getBoundingClientRect().height).to.be.below(48);
    });

    it('pages without moving earlier rows and says when a sort covers only loaded runs', async () => {
      await setViewport({ width: 1440, height: 900 });
      const el = await open();
      await waitUntil(() => subjects(el).length > 0);
      root(el).querySelector<HTMLElement>('[data-more=members]')!.click();
      await waitUntil(() => shown(el).includes('100 of 120 runs'));
      expect(subjects(el)[0]).to.equal('run-0');
      expect(lists().at(-1)!.searchParams.get('skip')).to.equal('50');
      const before = lists().length;
      [...root(el).querySelectorAll<HTMLElement>('th button')]
        .find((button) => button.textContent!.includes('Tools'))!
        .click();
      await waitUntil(() => shown(el).includes('Sorted within the 100 loaded'));
      expect(lists().length).to.equal(before);
    });

    it('withholds cost and offers no stop without the permissions', async () => {
      await setViewport({ width: 1440, height: 900 });
      const el = await open('?group=all', ['view_flows']);
      await waitUntil(() => subjects(el).length > 0);
      expect(shown(el)).not.to.include('$ est.');
      expect(shown(el)).not.to.include('0.50');
      root(el)
        .querySelector<HTMLElement>('[data-window="run-0"] .row-actions button')
        ?.click();
      await el.updateComplete;
      expect(shown(el)).not.to.match(/\bStop\b/);
    });

    it('offers a retry when the list cannot be read', async () => {
      status = 500;
      const el = await open();
      await waitUntil(() => shown(el).includes('Runs could not refresh.'));
      status = 200;
      [...root(el).querySelectorAll('.notice[role=alert]')]
        .find((notice) => notice.textContent!.includes('Runs could not'))!
        .querySelector<HTMLElement>('.btn')!
        .click();
      await waitUntil(() => subjects(el).length > 0);
    });
  });

  for (const keyboard of [false, true]) {
    it(`announces the list heading with a ring only after keyboard navigation (${keyboard})`, async () => {
      await loadShoelaceTokens();
      trackInputModality();
      try {
        document.dispatchEvent(
          keyboard
            ? new KeyboardEvent('keydown', { key: 'Enter' })
            : new PointerEvent('pointerdown')
        );
        const view = await mount(true);
        const root = page(view)!.shadowRoot!;
        await waitUntil(() => root.activeElement?.localName === 'h1');
        expect(getComputedStyle(root.activeElement!).outlineStyle).to.equal(
          keyboard ? 'solid' : 'none'
        );
      } finally {
        resetInputModalityForTests();
      }
    });
  }

  function mixedRuns(model = 'Review model', extraRows = 0): void {
    const rows = [
      {
        ...run(1),
        status: 'FAILED',
        outcome: 'failed',
        subject: 'Review failed',
        runner_name: 'Local runner',
        model_alias: model,
        cause_label: 'Runner unavailable',
        tool_calls_count: 7,
        routing_reason: 'waiting_for_available_runner',
        resume_of: 'earlier',
        resume_totals: { total_tokens: 52600, estimated_cost: 0.19 },
      },
      run(2),
      { ...run(3), status: 'CANCELLED', outcome: 'cancelled' },
      ...Array.from({ length: extraRows }, (_, i) => run(i + 4)),
    ];
    (window.fetch as sinon.SinonStub).callsFake(async (input: string) => {
      const url = new URL(input, location.origin);
      calls.push(url);
      const statuses = url.searchParams.getAll('status');
      const items = rows.filter(
        (row) => !statuses.length || statuses.includes(row.outcome)
      );
      if (url.pathname.endsWith('/runs/groups'))
        return json({
          as_of: AS_OF,
          items: [group('flow-a', rows[0]!.flow_name, items.length, 1)],
          next_cursor: null,
        });
      if (url.pathname.endsWith('/runs/count'))
        return json({
          matched: items.length,
          total: rows.length,
          groups: { flow: 1, outcome: items.length, cause: 1 },
        });
      if (url.pathname.endsWith('/flow-a/count'))
        return json({ matched: items.length });
      if (url.pathname.endsWith('/flow-a/runs'))
        return json({ items, next_cursor: null });
      return json([]);
    });
  }

  for (const query of ['status=failed', 'outcome=failed']) {
    it('opens only failures on the first read for ' + query, async () => {
      mixedRuns();
      history.replaceState(null, '', '/console/runs?' + query);
      const view = await mount(true);
      const target = page(view) as ConsoleRunsPage;
      const root = target.shadowRoot!;
      await waitUntil(() => root.querySelector('button.toggle'));
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.querySelector('.member a.case'));
      expect(target.viewState.outcomes).to.deep.equal(['failed']);
      expect(root.querySelector('[aria-label="Remove filter Failed"]')).to
        .exist;
      for (const path of [
        'groups',
        'count',
        'groups/flow/flow-a/count',
        'groups/flow/flow-a/runs',
      ]) {
        const reads = calls.filter((url) =>
          url.pathname.endsWith('/runs/' + path)
        );
        expect(reads, path).not.to.be.empty;
        for (const { searchParams } of reads) {
          expect(searchParams.getAll('status'), path).to.deep.equal(['failed']);
          expect(searchParams.has('exact_status')).to.be.false;
          expect(searchParams.has('started_after')).to.be.false;
        }
      }
      expect(
        [...root.querySelectorAll('.member a.case')].map((a) =>
          a.getAttribute('href')
        )
      ).to.deep.equal(['/console/runs/run-1']);
      expect(root.querySelector('.run-rows')!.textContent).not.to.match(
        /Subject [23]/
      );
    });
  }

  it('only accepts the single legacy failed bookmark without explicit status filters', () => {
    for (const search of [
      'outcome=FAILED',
      'outcome=succeeded',
      'outcome=failed,running',
      'outcome=failed&outcome=failed',
      'outcome=failed&status=',
      'outcome=failed&exact_status=SUCCEEDED',
    ]) {
      expect(defaultRunsState(search).outcomes, search).to.deep.equal([]);
    }
    const explicit = defaultRunsState(
      'outcome=failed&status=succeeded&status=running'
    );
    expect(explicit.outcomes).to.have.members(['succeeded', 'running']);
    expect(
      defaultRunsState('outcome=failed&exact_status=SUCCEEDED').exact
    ).to.equal('SUCCEEDED');
  });

  it('leaves unrelated outcome values alone when writing filters', async () => {
    history.replaceState(
      null,
      '',
      '/console/runs?outcome=failed&outcome=other&status=succeeded'
    );
    const root = page(await mount(true))!.shadowRoot!;
    await waitUntil(() => root.querySelector('button.toggle'));
    root
      .querySelector<HTMLButtonElement>(
        '[aria-label="Remove filter Succeeded"]'
      )!
      .click();
    expect(
      new URLSearchParams(location.search).getAll('outcome')
    ).to.deep.equal(['failed', 'other']);
  });

  it('clears a saved failed outcome without disturbing unrelated parameters', async () => {
    history.replaceState(
      null,
      '',
      '/console/runs?outcome=failed&flow_id=flow-a&extra=keep#section'
    );
    const root = page(await mount(true))!.shadowRoot!;
    await waitUntil(() => root.querySelector('button.toggle'));
    const clear = root.querySelector<HTMLButtonElement>(
      '[aria-label="Remove filter Failed"]'
    );
    expect(clear).to.exist;
    clear!.click();
    const url = new URL(location.href);
    expect(url.searchParams.has('outcome')).to.be.false;
    expect(url.searchParams.get('extra')).to.equal('keep');
    expect(url.searchParams.get('flow_id')).to.equal('flow-a');
    expect(url.hash).to.equal('#section');
    expect(defaultRunsState(url.search).outcomes).to.be.empty;
  });

  describe('Desktop member details', () => {
    let prior: { width: number; height: number };
    beforeEach(async () => {
      prior = { width: innerWidth, height: innerHeight };
      await setViewport({ width: 1440, height: 900 });
      await loadShoelaceTokens();
    });
    afterEach(async () => {
      await setViewport(prior);
    });
    it('uses the desktop row width for keyboard-accessible run details', async () => {
      mixedRuns();
      const view = await mount(true);
      const root = page(view)!.shadowRoot!;
      await waitUntil(() => root.querySelector('button.toggle'));
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.querySelector('.member a.case'));
      const toggle = root.querySelector<HTMLElement>(
        '[aria-label="Details for Review failed"]'
      )!;
      toggle.focus();
      await sendKeys({ press: 'Enter' });
      await nextFrame();
      const list = root.querySelector<HTMLElement>('.run-details dl')!;
      const rect = list.getBoundingClientRect();
      const table = root.querySelector('table')!;
      expect(toggle.getAttribute('aria-controls')).to.equal(list.id);
      expect(toggle.getAttribute('aria-expanded')).to.equal('true');
      expect(rect.width).to.be.greaterThan(table.clientWidth / 2);
      expect(rect.height).to.be.lessThan(rect.width);
      expect(list.scrollWidth).to.be.at.most(list.clientWidth + 1);
      expect(list.textContent).to.contain('Estimated cost');
      expect(list.textContent).to.contain('waiting for available runner');
      expect(list.querySelector('a')?.getAttribute('href')).to.equal(
        '/console/runs/earlier'
      );
      expect(
        root.querySelectorAll('.member')[1]!.getBoundingClientRect().top
      ).to.be.at.least(rect.bottom);
      expect(root.activeElement).to.equal(toggle);
      await sendKeys({ press: 'Space' });
      await nextFrame();
      expect(root.activeElement).to.equal(toggle);
      expect(toggle.getAttribute('aria-expanded')).to.equal('false');
      expect(root.querySelector('.run-details dl')).not.to.exist;
    });

    it('measures the expanded member and keeps offscreen rows out of the table', async () => {
      await setViewport({ width: 1280, height: 560 });
      mixedRuns('Review model', 12);
      const root = page(await mount(true))!.shadowRoot!;
      await waitUntil(() => root.querySelector('button.toggle'));
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() =>
        root.querySelector('table > tbody > tr[aria-hidden]')
      );
      const row = root.querySelector<HTMLElement>('.member')!;
      const member = row.closest('tbody')!;
      const closed = member.getBoundingClientRect().height;
      row.querySelector<HTMLButtonElement>('.detail-toggle')!.click();
      await nextFrame();
      expect(member.getBoundingClientRect().height).to.be.greaterThan(closed);
      expect(member.querySelector('.run-details')).to.exist;
      expect(root.querySelectorAll('.member').length).to.be.lessThan(15);
      expect(root.querySelector('table > tr')).not.to.exist;
    });

    it('wraps long model names and keeps restricted costs out of expanded details', async () => {
      const model = 'review'.repeat(18);
      mixedRuns(model);
      const view = await mount(true, ['view_flows']);
      const root = page(view)!.shadowRoot!;
      await waitUntil(() => root.querySelector('button.toggle'));
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.querySelector('.member a.case'));
      root
        .querySelector<HTMLElement>('[aria-label="Details for Review failed"]')!
        .click();
      await nextFrame();
      const list = root.querySelector<HTMLElement>('.run-details dl')!;
      expect(list.textContent).to.contain(model);
      expect(list.textContent).not.to.match(
        /Estimated cost|Combined|tokens|\$/
      );
      const alias = list.querySelector<HTMLElement>('.execution-model-alias')!;
      expect(alias.scrollWidth).to.be.at.most(alias.clientWidth + 1);
      expect(list.scrollWidth).to.be.at.most(list.clientWidth + 1);
      cache.dispose();
      await waitUntil(() => root.querySelector('[role=alert]'));
      expect(root.querySelector('.run-details')).not.to.exist;
    });
  });

  it('keeps the legacy list when the switch is off', async () => {
    const view = await mount(false);
    await view.updateComplete;
    expect(page(view)).to.equal(null);
    expect(calls.some((url) => url.pathname.endsWith('/runs/groups'))).to.equal(
      false
    );
  });

  for (const key of ['flow', 'flow_id']) {
    it(`keeps ${key} links scoped through failure counts and clearing`, async () => {
      history.replaceState(
        history.state,
        '',
        '?' + key + '=flow-a&status=FAILED'
      );
      const view = await mount(true);
      await waitUntil(() =>
        calls.some((url) => url.pathname.endsWith('/runs/count'))
      );
      for (const url of calls.filter((url) =>
        url.pathname.includes('/runs/')
      )) {
        expect(url.searchParams.get('flow_id')).to.equal('flow-a');
        expect(url.searchParams.has('started_after')).to.equal(false);
        expect(url.searchParams.get('status')).to.equal('failed');
      }
      const root = page(view)!.shadowRoot!;
      root
        .querySelector<HTMLButtonElement>(
          '[aria-label="Remove filter One flow"]'
        )!
        .click();
      expect(new URLSearchParams(location.search).has(key)).to.equal(false);
    });
  }

  it('shows the run skeleton before rows and totals arrive', async () => {
    sinon.restore();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').returns(new Promise<Response>(() => {}));
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('[data-skeleton-row]')
    );
    const root = page(view)!.shadowRoot!;
    expect(root.querySelector('[data-skeleton-count]')).to.exist;
    expect(root.querySelector('button.toggle')).to.equal(null);
  });

  it('shows closed groups by flow and adds up the runs itself', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    const names = [...root.querySelectorAll('.group .name')].map(
      (node) => node.textContent
    );
    expect(names).to.deep.equal(['Review every pull request', 'CI triage']);
    for (const toggle of root.querySelectorAll('.toggle'))
      expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    const heading = root.querySelector('h1')!;
    expect(heading.textContent).to.equal('Runs');
    heading.focus();
    expect(getComputedStyle(heading).outlineStyle).to.equal('none');
    view.style.setProperty('--console-hairline', 'currentColor');
    const groupsList = root.querySelectorAll('.card > [role=listitem]');
    expect(getComputedStyle(groupsList[1]).borderTopStyle).to.equal('solid');
    const groups = calls.find((url) => url.pathname.endsWith('/runs/groups'))!;
    expect(groups.searchParams.get('by')).to.equal('flow');
    // Every group is on the page, so the page adds them up itself.
    expect(root.textContent).to.contain('412 of 412 runs');
    expect(calls.some((url) => url.pathname.endsWith('/runs/count'))).to.equal(
      false
    );
  });

  for (const [why, search, next] of [
    ['more groups follow', '', '2'],
    ['a filter hides some runs', '?status=failed', null],
  ] as const) {
    it('asks the server for the total when ' + why, async () => {
      history.replaceState(null, '', location.pathname + search);
      const stub = window.fetch as sinon.SinonStub;
      stub.callsFake(async (input: string) => {
        const url = new URL(input, location.origin);
        calls.push(url);
        if (url.pathname.endsWith('/runs/count'))
          return json({ matched: 9, total: 412, groups: { flow: 60 } });
        if (url.pathname.endsWith('/runs/groups'))
          return json({
            as_of: AS_OF,
            items: url.searchParams.has('cursor')
              ? []
              : [group('flow-a', 'Review every pull request', 9, 1)],
            next_cursor: url.searchParams.has('cursor') ? null : next,
          });
        return json([]);
      });
      const view = await mount(true);
      await waitUntil(() =>
        page(view)?.shadowRoot?.textContent?.includes('9 of 412 runs')
      );
      const counts = calls.filter((url) =>
        url.pathname.endsWith('/runs/count')
      );
      expect(counts).to.have.length(1);
      expect(counts[0].searchParams.get('as_of')).to.equal(AS_OF);
    });
  }

  it('keeps the count of one grouping apart from another', async () => {
    const view = await mount(true);
    const runs = () => page(view) as any;
    await waitUntil(() => runs()?.count?.groups.flow === 2);
    const read = sinon.spy(cache, 'read');
    runs().state = { ...runs().state, by: 'outcome', asOf: undefined };
    runs().start();
    await waitUntil(() => runs().count?.groups.outcome === 2);
    // The count held for the first grouping knows nothing of the second.
    for (const [i, [query]] of read.args.entries())
      if (query.resource === 'runs.count')
        expect((read.returnValues[i].hit as any)?.value).to.equal(undefined);
    read.restore();
  });

  it('lists range options shortest first, with all dates last', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLElement>('[aria-controls="run-filters"]')!.click();
    await waitUntil(() =>
      [...root.querySelectorAll('select')].some((select) =>
        [...select.options].some((option) => option.value === '1y')
      )
    );
    const select = [...root.querySelectorAll('select')].find((candidate) =>
      [...candidate.options].some((option) => option.value === '1y')
    )!;
    const values = [...select.options]
      .filter((option) => !option.disabled)
      .map((option) => option.value);
    expect(values).to.deep.equal(['24h', '7d', '30d', '90d', '1y', 'all']);
  });

  it('Review failures switches to Cause and failed, then offers all runs', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    const primary = root.querySelector<HTMLButtonElement>('.btn.primary')!;
    expect(primary.textContent!.trim()).to.equal('Review failures');
    calls.length = 0;
    primary.click();
    await waitUntil(() =>
      calls.some((url) => url.searchParams.get('by') === 'cause')
    );
    const read = calls.find((url) => url.searchParams.get('by') === 'cause')!;
    expect(read.searchParams.getAll('status')).to.include('failed');
    await waitUntil(
      () =>
        root.querySelector('.btn.primary')!.textContent!.trim() ===
        'Show all runs'
    );
    const selected = root.querySelector('[role="tab"][aria-selected="true"]')!;
    expect(selected.textContent!.trim()).to.equal('Cause');
  });

  it('keeps only the open row out of paint containment and restores focus', async () => {
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('.group .name')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.toggle')!.click();
    await waitUntil(() => root.querySelector('.member .menu button'));
    const [row, neighbour] = root.querySelectorAll<HTMLElement>('.member');
    const trigger = row.querySelector<HTMLButtonElement>('.menu button')!;
    trigger.click();
    await waitUntil(
      () => root.activeElement?.getAttribute('role') === 'menuitem'
    );
    expect(getComputedStyle(row).contentVisibility).to.equal('visible');
    expect(getComputedStyle(neighbour).contentVisibility).to.equal('auto');
    expect(getComputedStyle(root.querySelector('.card')!).overflow).to.equal(
      'visible'
    );
    root.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    );
    await waitUntil(() => root.activeElement === trigger);
    expect(root.querySelector('.menu-list')).to.equal(null);
    expect(getComputedStyle(row).contentVisibility).to.equal('auto');
  });

  it('keeps model and cost on one line and Stop running apart from Columns', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member td.numeric'));
    const tools = root.querySelector('.group-tools')!;
    const stop = tools.querySelector<HTMLElement>('.stop-group')!;
    const columns = tools.querySelector<HTMLElement>('.columns-tool')!;
    expect(stop.textContent!.trim()).to.equal('Stop running');
    // The view tool sits last at the edge, behind a divider.
    expect(
      stop.compareDocumentPosition(columns) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    expect(getComputedStyle(columns).paddingInlineStart).to.not.equal('0px');
    for (const cell of root.querySelectorAll<HTMLElement>('.member td.numeric'))
      expect(getComputedStyle(cell).whiteSpace).to.equal('nowrap');
    const model = root.querySelector<HTMLElement>('.member .execution-model');
    if (model) expect(getComputedStyle(model).flexWrap).to.equal('nowrap');
  });

  it('expands one group in place with its first 50 runs and Show more', async () => {
    const view = await mount(true);
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.toggle')!.click();
    await waitUntil(
      () =>
        [...root.querySelectorAll('button')].some(
          (button) => button.textContent!.trim() === 'Show more'
        ),
      'members render',
      { timeout: 4000 }
    );
    const link = root.querySelector<HTMLAnchorElement>('.member a.case')!;
    link.dispatchEvent(new PointerEvent('pointerdown'));
    expect(link.classList.contains('pending')).to.equal(true);
    link.dispatchEvent(new PointerEvent('pointercancel'));
    expect(link.classList.contains('pending')).to.equal(false);
    const member = calls.find((url) => url.pathname.endsWith('/runs'))!;
    expect(member.pathname).to.contain('/runs/groups/flow/flow-a/runs');
    expect(member.searchParams.get('limit')).to.equal('50');
    const more = [...root.querySelectorAll('button')].find(
      (button) => button.textContent!.trim() === 'Show more'
    )!;
    expect(more).to.exist;
    more.click();
    await waitUntil(() =>
      calls.some((url) => url.searchParams.get('cursor') === '50')
    );
    const second = calls.find(
      (url) => url.searchParams.get('cursor') === '50'
    )!;
    // Every later read of the view repeats the first read's snapshot.
    expect(second.searchParams.get('as_of')).to.equal(AS_OF);
  });

  it('distinguishes legacy statuses, skipped, cause and bounded Inbox links', () => {
    for (const exact of [
      'PENDING',
      'WAITING_FOR_HUMAN',
      'STOPPED',
      'TIMEOUT',
      'TIMED_OUT',
    ]) {
      const state = defaultRunsState(
        '?status=' + exact + '&range=week&flow_id=flow-a'
      );
      expect(runFilters(state).exact_status).to.equal(
        exact === 'TIMED_OUT' ? 'TIMEOUT' : exact
      );
      expect(state.range).to.equal('7d');
    }
    const params = runFilters(
      defaultRunsState(
        '?group=cause&status=FAILED&cause=timeout&from=2026-01-01&to=2026-01-30'
      )
    );
    expect(params).to.deep.include({
      status: ['failed'],
      cause: 'timeout',
      started_after: '2026-01-01',
      started_before: '2026-01-30',
    });
    expect(
      runFilters(defaultRunsState('?status=SKIPPED&skipped=hidden'))
        .include_skipped
    ).to.equal(true);
  });

  it('shows the runs a link names, not one closed group', async () => {
    for (const [query, path] of [
      [
        '?group=flow&status=failed&range=7d&flow_id=flow-a',
        '/flow/flow-a/runs',
      ],
      [
        '?group=cause&status=failed&range=7d&flow_id=flow-a&cause=limit_turns',
        '/cause/limit_turns/runs',
      ],
    ]) {
      calls = [];
      history.replaceState(null, '', location.pathname + query);
      const view = await mount(true);
      await waitUntil(() => calls.some((url) => url.pathname.endsWith(path)));
      const sent = calls.find((url) =>
        url.pathname.endsWith(path)
      )!.searchParams;
      expect(sent.get('flow_id')).to.equal('flow-a');
      expect(sent.getAll('status')).to.deep.equal(['failed']);
      const age = Date.now() - Date.parse(sent.get('started_after')!);
      expect(Math.round(age / 864e5)).to.equal(7);
      if (path.startsWith('/flow'))
        await waitUntil(() => page(view)?.shadowRoot?.querySelector('.member'));
      else expect(page(view)!.shadowRoot!.textContent).to.include('turn limit');
      view.remove();
    }
  });

  it('hides data on access loss, including an open review', async () => {
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member'));
    cache.dispose();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('You cannot see runs in this scope.');
    expect(root.querySelector('.member,work-selection-dialog')).not.to.exist;
  });

  it('never reads runs without view permission and never offers Stop without execute', async () => {
    const hidden = await mount(true, ['view_trackers']);
    await waitUntil(() =>
      page(hidden)?.shadowRoot?.querySelector('[role=alert]')
    );
    expect(calls.filter((url) => url.pathname.includes('/runs/'))).to.be.empty;
    const reader = await mount(true, ['view_flows']);
    await waitUntil(() =>
      page(reader)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(reader)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member'));
    expect(root.querySelector('[data-anchor^="stop:"],.menu')).to.equal(null);
  });

  it('drops restricted sorts and price coverage without losing the permitted sort', async () => {
    history.replaceState(null, '', '?sort=-cost,subject,-tokens-cached');
    const view = await mount(true, ['view_flows']);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member'));
    expect(root.textContent).not.to.match(
      /priced|No price|\$1\.50|Estimated cost/
    );
    expect(
      root.querySelector(
        '[data-sort-key="cost"],[data-sort-key^="tokens"],option[value*="tokens"],option[value*="cost"]'
      )
    ).to.equal(null);
    const reads = calls.filter((url) => url.pathname.endsWith('/runs'));
    expect(reads.map((url) => url.searchParams.get('sort'))).to.deep.equal([
      'subject',
    ]);
    expect(new URLSearchParams(location.search).get('sort')).to.equal(
      'subject'
    );
    const classic = await mount(false, ['view_flows']);
    await classic.updateComplete;
    const columns = classic['table'].pickerColumns.map((column) => column.id);
    expect(columns).to.include('tools');
    expect(columns.filter((id) => id.startsWith('tokens') || id === 'cost')).to
      .be.empty;
  });

  it('preserves filters, focus and a windowed multi-page expansion on Back', async () => {
    history.replaceState(
      null,
      '',
      '?group=cause&status=FAILED&range=week#work'
    );
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('[data-more=members]'));
    root.querySelector<HTMLButtonElement>('[data-more=members]')!.click();
    await waitUntil(() =>
      root.querySelector('.group-tools')?.textContent?.includes('100')
    );
    expect(root.querySelectorAll('.member').length).to.be.lessThan(50);
    const link = root.querySelector<HTMLAnchorElement>('.member a.case')!;
    const anchor = link.dataset.anchor;
    link.focus();
    view.remove();
    const restored = await mount(true);
    await waitUntil(
      () =>
        page(restored)?.shadowRoot?.activeElement?.getAttribute(
          'data-anchor'
        ) === anchor
    );
    const back = page(restored)!.shadowRoot!;
    expect(
      back.querySelector('button.toggle')!.getAttribute('aria-expanded')
    ).to.equal('true');
    expect(back.querySelector('.group-tools')!.textContent).to.include('100');
    expect(back.querySelector('[aria-selected=true]')!.textContent).to.contain(
      'Cause'
    );
    expect(location.hash).to.equal('#work');
  });

  it('restores the saved offset without adding the moving outlet position', async () => {
    history.replaceState(null, '', '/console/runs?group=flow#work');
    setConsoleSession({ enabled: true, cache, permissions: ['view_flows'] });
    const mountPage = (entering: boolean) =>
      fixture<HTMLElement>(
        html` <main style="height:550px; overflow:auto">
          <flow-executions-view
            style=${entering ? 'display:block;transform:translateY(8px)' : 'display:block'}
            .consoleSession=${{ enabled: true, cache, permissions: ['view_flows'], transitioned: true }}
          >
          </flow-executions-view>
        </main>`
      );
    const main = await mountPage(false);
    const root = page(
      main.querySelector<FlowExecutionsView>('flow-executions-view')!
    )!.shadowRoot!;
    await waitUntil(() => root.querySelector('button.toggle'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('a.case'));
    root.querySelector<HTMLButtonElement>('[data-more=members]')!.click();
    await waitUntil(() =>
      root.querySelector('.group-tools')!.textContent!.includes('100')
    );
    main.scrollTop = Math.floor(main.scrollHeight * 0.75);
    const visibleLink = () =>
      [...root.querySelectorAll<HTMLAnchorElement>('.member a.case')].find(
        (a) => {
          const top = a.getBoundingClientRect().top;
          return top > 100 && top < 450;
        }
      );
    await waitUntil(visibleLink);
    await nextFrame();
    const link = visibleLink()!;
    link.focus();
    link.addEventListener('click', (event) => event.preventDefault());
    link.click();
    const offset = main.scrollTop;
    main.remove();
    // A cached first page can be ready long before the saved window exists.
    sinon
      .stub(cache, 'peek')
      .callThrough()
      .withArgs(sinon.match({ resource: 'runs.group.runs', cursor: '50' }))
      .returns(undefined);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const suffix = (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/cursor=50/))
      .callsFake(async () => {
        await gate;
        return json({
          items: Array.from({ length: 50 }, (_, i) => run(50 + i)),
          next_cursor: '100',
        });
      });
    suffix.resetHistory();
    calls.length = 0;
    const back = await mountPage(true);
    const restored = page(
      back.querySelector<FlowExecutionsView>('flow-executions-view')!
    )!.shadowRoot!;
    await waitUntil(() => suffix.called);
    await nextFrame();
    await nextFrame();
    expect(restored.activeElement?.matches('a.case')).not.to.equal(true);
    release();
    await waitUntil(() => restored.activeElement?.matches('a.case'));
    await nextFrame();
    expect((restored.activeElement as HTMLAnchorElement).href).to.equal(
      link.href
    );
    expect(back.scrollTop).to.equal(offset);
    expect(suffix.callCount).to.equal(1);
    expect(calls.filter((url) => url.pathname.includes('/cases/run/'))).to.be
      .empty;
  });

  it('keeps 44px targets, keyboard menus, filters and focus return at 390px', async () => {
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    try {
      await setViewport({ width: 390, height: 844 });
      const view = await mount(true);
      await waitUntil(() =>
        page(view)?.shadowRoot?.querySelector('button.toggle')
      );
      const root = page(view)!.shadowRoot!;
      const tab = root.querySelector<HTMLButtonElement>(
        '[aria-selected=true]'
      )!;
      tab.focus();
      await sendKeys({ press: 'ArrowRight' });
      await waitUntil(
        () => root.activeElement?.textContent?.trim() === 'Outcome'
      );
      const filters = root.querySelector<HTMLButtonElement>(
        '[aria-controls=run-filters]'
      )!;
      filters.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => root.querySelector('sl-drawer[open]'));
      await sendKeys({ press: 'Escape' });
      await waitUntil(
        () =>
          root.activeElement === filters &&
          !root.querySelector('sl-drawer[open]')
      );
      await waitUntil(() => root.querySelector('button.toggle:not(:disabled)'));
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.querySelector('.member button.icon'));
      const more = root.querySelector<HTMLButtonElement>(
        '.member button.icon'
      )!;
      more.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => root.activeElement?.matches('[role=menuitem]'));
      await sendKeys({ press: 'Escape' });
      await waitUntil(() => root.activeElement === more);
      for (const node of root.querySelectorAll<HTMLElement>(
        'button,.case,summary,.execution-subject-link,select'
      )) {
        const box = node.getBoundingClientRect();
        if (!box.width) continue;
        expect(box.width, node.className).to.be.at.least(44);
        expect(box.height, node.className).to.be.at.least(44);
      }
    } finally {
      await setViewport(viewport);
    }
  });

  it('sends exact group scope and shows stopped, finished and rejected attempts separately', async () => {
    history.replaceState(
      null,
      '',
      '?flow=flow-a&range=day&exact_status=PENDING&runner_id=r&tracker_id=t'
    );
    const stub = window.fetch as sinon.SinonStub;
    const receipts = ['applied', 'already', 'rejected'];
    let body: WorkSelectionRequest | undefined;
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    // The link names one flow, so its runs are already on show.
    await waitUntil(() => root.querySelector('.member'));
    stub.callsFake(async (input: string, init: RequestInit) => {
      const url = new URL(input, location.origin);
      if (url.pathname.endsWith('/preview')) {
        body = JSON.parse(String(init.body));
        return json({
          id: 's',
          eligible_count: 3,
          already_count: 0,
          changed_count: 0,
          blocked_count: 0,
          items_preview: [
            {
              target_id: 'a',
              outcome: 'eligible',
              name: 'Flow',
              subject: 'Specific change',
            },
          ],
          next_cursor: null,
        });
      }
      if (url.pathname.endsWith('/apply'))
        return json({
          id: 's',
          state: 'applied',
          counts: { eligible: 3, already: 1, applied: 1, rejected: 1 },
        });
      const outcome = url.searchParams.get('outcome');
      return json({
        items: [
          {
            target_id: outcome,
            name: 'Flow',
            subject: 'Change ' + outcome,
            outcome,
          },
        ],
        next_cursor: null,
      });
    });
    const trigger = root.querySelector<HTMLButtonElement>(
      '[data-anchor^="stop:"]'
    )!;
    trigger.click();
    const dialog = root.querySelector('work-selection-dialog')!.shadowRoot!;
    await waitUntil(() => dialog.querySelector('.confirm'));
    expect(dialog.textContent).to.contain('Specific change');
    expect(body?.scope.type).to.equal('query');
    if (body?.scope.type === 'query') {
      expect(body.scope.as_of).to.equal(AS_OF);
      expect(body.scope.group).to.deep.equal({ by: 'flow', key: 'flow-a' });
      expect(body.scope.filters).to.deep.include({
        flow_id: 'flow-a',
        exact_status: 'PENDING',
        active_only: true,
        runner_id: 'r',
        tracker_id: 't',
      });
    }
    dialog.querySelector<HTMLButtonElement>('.confirm')!.click();
    await waitUntil(
      () => dialog.querySelectorAll('.receipts .item').length === 3
    );
    for (const [index, label] of [
      'Stopped',
      'Already finished',
      'Rejected',
    ].entries())
      expect(
        dialog.querySelector('[data-outcome=' + receipts[index] + ']')!
          .textContent
      ).to.include(label);
  });

  it('keeps the previous snapshot on refresh failure and retries counts separately', async () => {
    history.replaceState(null, '', location.pathname + '?q=review');
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member a.case'));
    const stub = window.fetch as sinon.SinonStub;
    stub.callsFake(async () => json({}, 503));
    root.querySelector<HTMLButtonElement>('.refresh')!.click();
    await waitUntil(() =>
      root.textContent?.includes('Run groups could not refresh.')
    );
    expect(root.textContent).to.contain('Last updated');
    expect(root.querySelector('.member a.case')).to.exist;
    expect(
      root.querySelector<HTMLButtonElement>('[data-anchor^="stop:"]')!.disabled
    ).to.be.true;
    stub.callsFake(async (input: string) => {
      const url = new URL(input, location.origin);
      if (url.pathname.endsWith('/runs/groups'))
        return json({
          as_of: AS_OF,
          items: [group('flow-a', 'Updated', 3, 1)],
          next_cursor: null,
        });
      if (url.pathname.endsWith('/runs'))
        return json({ items: [run(2)], next_cursor: null });
      return json({}, 503);
    });
    root.querySelector<HTMLButtonElement>('.notice button')!.click();
    await waitUntil(() =>
      root.textContent?.includes('Run count could not refresh.')
    );
    expect(root.textContent).to.contain('Updated');
    expect(root.textContent).to.contain('Count unavailable');
    stub.callsFake(async () =>
      json({ matched: 3, total: 7, groups: { flow: 1 } })
    );
    root.querySelector<HTMLButtonElement>('.notice button')!.click();
    await waitUntil(() => root.textContent?.includes('3 of 7 runs'));
    expect(root.textContent).not.to.contain('Run count could not refresh.');
  });

  it('distinguishes no runs from no matches and offers the appropriate exit', async () => {
    history.replaceState(null, '', '?range=all&q=missing');
    (window.fetch as sinon.SinonStub).callsFake(async (input: string) =>
      input.includes('/runs/groups')
        ? json({ as_of: AS_OF, items: [], next_cursor: null })
        : json({ matched: 0, total: 0, groups: { flow: 0 } })
    );
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('.empty button')
    );
    const root = page(view)!.shadowRoot!;
    expect(root.textContent).to.contain('No matching runs');
    root.querySelector<HTMLButtonElement>('.empty button')!.click();
    await waitUntil(() =>
      root.querySelector('.empty a[href="/console/flows"]')
    );
    expect(root.querySelector('.count')?.textContent?.trim()).to.equal('');
  });

  it('shows a partial subtotal and keeps subject and CI links distinct from case navigation', async () => {
    const stub = window.fetch as sinon.SinonStub;
    stub.callsFake(async (input: string) => {
      if (input.includes('/runs/groups?'))
        return json({
          as_of: AS_OF,
          items: [{ ...group('flow-a', 'Review work', 3, 1), priced_runs: 2 }],
          next_cursor: null,
        });
      if (input.includes('/runs?'))
        return json({
          items: [
            {
              ...run(1),
              trigger_subject_ci: 'Build',
              trigger_subject_ci_url: 'https://example.com/build',
            },
            {
              ...run(2),
              subject_url: 'javascript:void(0)',
              estimated_cost_usd: null,
            },
          ],
          next_cursor: null,
        });
      return json({ matched: 3, total: 3, groups: { flow: 1 } });
    });
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    expect(root.textContent).to.contain('2 of 3 priced');
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member a.case'));
    const external = root.querySelectorAll<HTMLAnchorElement>(
      '.member a.execution-subject-link'
    );
    expect(external).to.have.length(2);
    for (const a of external) {
      expect(a.target).to.equal('_blank');
      expect(a.rel).to.equal('noopener noreferrer');
    }
    expect(root.querySelector('a[href^="javascript:"]')).not.to.exist;
    expect(root.textContent).to.contain('No price');
  });

  it('keeps every legacy column available and requests multi-column sorting from the server', async () => {
    const prior = { width: window.innerWidth, height: window.innerHeight };
    try {
      await setViewport({ width: 1440, height: 900 });
      const view = await mount(true);
      await waitUntil(() =>
        page(view)?.shadowRoot?.querySelector('button.toggle')
      );
      const root = page(view)!.shadowRoot!;
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.querySelector('column-picker'));
      const picker = root.querySelector('column-picker')!;
      for (const id of ['tokens-in', 'tokens-out', 'tokens-cached'])
        picker.dispatchEvent(
          new CustomEvent('column-toggle', { detail: { id, visible: true } })
        );
      const ids = [
        'flow',
        'subject',
        'status',
        'started',
        'duration',
        'model',
        'tools',
        'tokens',
        'tokens-in',
        'tokens-out',
        'tokens-cached',
        'cost',
      ];
      await waitUntil(
        () => root.querySelectorAll('[data-sort-key]').length === ids.length
      );
      expect(
        Array.from(
          root.querySelectorAll<HTMLElement>('[data-sort-key]'),
          (el) => el.dataset.sortKey
        )
      ).to.deep.equal(ids);
      root.querySelector<HTMLButtonElement>('[data-sort-key="cost"]')!.click();
      await waitUntil(() =>
        calls.some((c) => c.searchParams.get('sort') === '-cost')
      );
      root
        .querySelector<HTMLButtonElement>('[data-sort-key="subject"]')!
        .dispatchEvent(new MouseEvent('click', { shiftKey: true }));
      await waitUntil(() =>
        calls.some((c) => c.searchParams.get('sort') === '-cost,-subject')
      );
      expect(root.querySelectorAll('[aria-sort="descending"]')).to.have.length(
        2
      );
    } finally {
      await setViewport(prior);
    }
  });

  it('keeps the legacy raw status distinct from a linked failure bucket', () => {
    for (const exact of [
      'RUNNING',
      'SUCCEEDED',
      'FAILED',
      'CANCELLED',
      'SKIPPED',
    ]) {
      const legacy = defaultRunsState('?flow_id=flow-a&status=' + exact);
      expect(runFilters(legacy).exact_status).to.equal(exact);
      expect(legacy.range).to.equal('all');
    }
    const inbox = defaultRunsState('?group=cause&status=FAILED');
    expect(runFilters(inbox).exact_status).to.equal(undefined);
    expect(inbox.range).to.equal('30d');
  });

  it('rejects late counts from a superseded failure filter', async () => {
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    let late!: (value: Response) => void;
    (window.fetch as sinon.SinonStub).callsFake(async (input: string) => {
      const url = new URL(input, location.origin);
      if (url.pathname.endsWith('/runs/groups'))
        return json({
          as_of: AS_OF,
          items: [group('flow-a', 'Review work', 3, 1)],
          next_cursor: null,
        });
      if (url.searchParams.get('status') === 'failed')
        return new Promise<Response>((resolve) => {
          late = resolve;
        });
      return json({ matched: 17, total: 20, groups: { flow: 1, cause: 1 } });
    });
    const action = root.querySelector<HTMLButtonElement>(
      '.page-head .primary'
    )!;
    action.click();
    await waitUntil(() => !!late);
    action.click();
    await waitUntil(() =>
      root.querySelector('.count')?.textContent?.includes('17 of 20')
    );
    late(json({ matched: 1, total: 20, groups: { cause: 1 } }));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(root.querySelector('.count')?.textContent).to.contain('17 of 20');
  });

  for (const status of [401, 403]) {
    for (const action of ['Stop', 'Retry']) {
      it(`retires a held ${action} and its Back entry on a ${status} refresh`, async () => {
        if (action === 'Stop') {
          (window.fetch as sinon.SinonStub)
            .withArgs(sinon.match(/\/runs(?:\?|$)/))
            .callsFake(async () =>
              json({
                items: [
                  {
                    ...run(0),
                    status: 'RUNNING',
                    outcome: 'running',
                    end_time: null,
                    can_stop: true,
                    can_retry: false,
                  },
                ],
                next_cursor: null,
              })
            );
        }
        const view = await mount(true);
        const root = page(view)!.shadowRoot!;
        await waitUntil(() => root.querySelector('button.toggle'));
        root.querySelector<HTMLButtonElement>('button.toggle')!.click();
        await waitUntil(() => root.querySelector('.member .menu button'));
        root.querySelector<HTMLButtonElement>('.member .menu button')!.click();
        await waitUntil(() => root.querySelector('.menu-list button'));
        root.querySelector<HTMLButtonElement>('.menu-list button')!.click();
        const dialog = document.querySelector('confirm-dialog')!;
        await waitUntil(
          () => !!dialog.shadowRoot?.querySelector('sl-dialog[open]')
        );
        expect(dialog.shadowRoot!.textContent).to.include(
          action === 'Stop' ? 'Stop the run' : 'Run again'
        );
        const writes: string[] = [];
        (window.fetch as sinon.SinonStub).callsFake(
          async (url: string, init?: RequestInit) => {
            if ((init?.method ?? 'GET') !== 'GET') {
              writes.push(url);
              throw new Error('Unexpected write');
            }
            return json({ detail: { code: 'challenge_expired' } }, status);
          }
        );
        root.querySelector<HTMLButtonElement>('.refresh')!.click();
        await waitUntil(() => cache.disposed);
        await dialog.updateComplete;
        expect(!!dialog.shadowRoot!.querySelector('sl-dialog[open]')).to.be
          .false;
        expect(dialog.shadowRoot!.textContent).not.to.include(
          'Review every pull request'
        );
        expect(root.textContent).not.to.include('Review every pull request');
        view.remove();
        const back = await mount(true);
        expect(page(back)?.shadowRoot?.textContent).not.to.include(
          'Review every pull request'
        );
        expect(writes).to.deep.equal([]);
        dialog.remove();
      });
    }
  }
  it('previews a retry, keeps it pending and returns focus on refusal', async () => {
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = page(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member .menu button'));
    let finish!: (value: Response) => void;
    let sends = 0;
    (window.fetch as sinon.SinonStub).callsFake(async (input: string) => {
      if (input.endsWith('/retry')) {
        sends++;
        return new Promise<Response>((resolve) => {
          finish = resolve;
        });
      }
      return json({});
    });
    root.querySelector<HTMLButtonElement>('.member .menu button')!.click();
    await waitUntil(() => root.querySelector('.menu-list button'));
    root.querySelector<HTMLButtonElement>('.menu-list button')!.click();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => confirm());
    expect(sends).to.equal(0);
    confirm()!.click();
    await waitUntil(() =>
      root.querySelector('.member')?.textContent?.includes('Starting')
    );
    expect(root.querySelector('.member')!.querySelector('.menu')).not.to.exist;
    finish(json({ detail: 'This flow was retired.' }, 409));
    await waitUntil(() => root.querySelector('.member .refusal'));
    expect(root.querySelector('.member')!.textContent).to.contain(
      'This flow was retired.'
    );
    expect(sends).to.equal(1);
    await waitUntil(
      () => root.activeElement === root.querySelector('.member .menu button')
    );
    document.querySelector('confirm-dialog')?.remove();
  });

  it('wraps the toolbar before the count can extend past a narrow pane', async () => {
    const viewport = { width: innerWidth, height: innerHeight };
    try {
      await setViewport({ width: 767, height: 844 });
      const view = await mount(true);
      await waitUntil(() =>
        page(view)
          ?.shadowRoot?.querySelector('.count')
          ?.textContent?.includes('412')
      );
      const root = page(view)!.shadowRoot!;
      const search = root.querySelector('.search')!.getBoundingClientRect();
      const count = root.querySelector('.count')!.getBoundingClientRect();
      expect(count.top).to.be.at.least(search.bottom);
      expect(count.right).to.be.at.most(innerWidth);
    } finally {
      await setViewport(viewport);
    }
  });
});
