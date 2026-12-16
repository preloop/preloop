import type { WorkSelectionDialog } from '../../components/work-selection';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { FlowsView } from './flows-view';
import './flows-view';
import type { ConsoleFlowGroups } from './grouped-flows';

const json = (data: unknown, status = 200, total = '427'): Response =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json', 'X-Total-Count': total },
  });

const group = (key: string, label: string, flows: number, paused = 0) => ({
  key,
  label,
  detail: 'Pull requests',
  flows,
  paused,
  retired: 0,
  latest_status: 'FAILED',
  latest_run_at: '2026-12-01T00:00:00Z',
});

const member = (i: number, extra: Record<string, unknown> = {}) => ({
  id: 'flow-' + i,
  name: 'Example flow ' + i,
  is_enabled: true,
  retired_at: null,
  config_revision: 3,
  trigger_event_source: 'manual',
  trigger_event_types: null,
  last_run: {
    id: 'run-' + i,
    status: 'SUCCEEDED',
    start_time: '2026-12-01T00:00:00Z',
  },
  total_runs: 4,
  ...extra,
});

const summary = (i: number, extra: Record<string, unknown> = {}) => ({
  id: 'flow-' + i,
  name: 'Example flow ' + i,
  is_enabled: true,
  trigger_event_source: 'webhook',
  execution_stats: { total_execs: 1 },
  ...extra,
});

const ALL = ['view_flows', 'edit_flows', 'execute_flows', 'create_flows'];

describe('Grouped Flows and retirement on the new console', () => {
  let cache: ConsoleReadCache;
  let fetchStub: sinon.SinonStub;
  let reads: URL[];
  let posts: Array<{ url: URL; body: any }>;
  let summaries: () => unknown[];

  const mount = (permissions: string[] | null = ALL): Promise<FlowsView> =>
    fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: true, cache, permissions, transitioned: true }}
      ></flows-view>`
    );
  const groups = (view: FlowsView): ConsoleFlowGroups | null =>
    view.shadowRoot!.querySelector('console-flow-groups');
  const groupRoot = (view: FlowsView): ShadowRoot => groups(view)!.shadowRoot!;
  const chooseGrouping = async (view: FlowsView, value: string) => {
    const select = view.shadowRoot!.querySelector<
      HTMLElement & { value: string }
    >('sl-select.group-filter')!;
    select.value = value || 'none';
    select.dispatchEvent(new Event('sl-change'));
    await view.updateComplete;
  };
  const selectedText = (root: ShadowRoot): string =>
    root.querySelector('.selected-count')!.textContent!.replace(/\s+/g, ' ');
  const button = (root: ShadowRoot, text: string): HTMLButtonElement =>
    [...root.querySelectorAll<HTMLButtonElement>('button')].find(
      (candidate) => candidate.textContent!.trim() === text
    )!;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      scope: 'own',
      account: 'one',
      accessRevision: '1',
    });
    reads = [];
    posts = [];
    summaries = () => [summary(1)];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(consoleRouteLoaders, 'flow-view').resolves();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if (init?.method === 'POST') {
        const body = JSON.parse(String(init.body ?? '{}'));
        posts.push({ url, body });
        if (path.endsWith('/work-selections/preview'))
          return json({
            id: 'sel-1',
            kind: 'flow',
            action: body.action,
            expires_at: '2026-12-16T13:00:00Z',
            query_hash: 'h',
            eligible_count: 2,
            already_count: 0,
            blocked_count: 0,
            changed_count: 0,
            items_preview: [
              {
                target_id: 'flow-1',
                name: 'Example flow 1',
                outcome: 'eligible',
                reason: null,
              },
            ],
            next_cursor: null,
          });
        return json({});
      }
      reads.push(url);
      if (path.endsWith('/flows/groups'))
        return json({
          items: [
            group('reviews', 'Reviews', 124, 17),
            group('scheduled', 'Scheduled', 64, 0),
          ],
          next_cursor: null,
        });
      if (path.endsWith('/flows/count'))
        return json({ matched: 427, total: 431 });
      if (/\/flows\/groups\/[^/]+\/[^/]+\/flows$/.test(path)) {
        const cursor = url.searchParams.get('cursor');
        return json(
          cursor
            ? { items: [member(51)], next_cursor: null }
            : {
                items: [
                  member(1),
                  member(2, { is_enabled: false }),
                  member(3, {
                    is_enabled: false,
                    retired_at: '2026-12-01T00:00:00Z',
                    last_run: null,
                    total_runs: 0,
                  }),
                ],
                next_cursor: '50',
              }
        );
      }
      if (path.endsWith('/flows/summary')) {
        if (url.searchParams.get('limit') === '0') return json([]);
        return json(summaries());
      }
      return json([]);
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('invalidates the frozen review when selection changes and retries only failed ids', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    button(root, 'Select 124').click();
    await groups(view)!.updateComplete;
    const dialog = root.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    )!;
    const open = sinon.stub(dialog, 'open');
    button(root, 'Pause')!.click();
    const [review] = open.firstCall.args;
    expect(review.isCurrent?.()).to.equal(true);
    expect(review.retry(['failed-id'])).to.deep.equal({
      kind: 'flow',
      action: 'pause',
      scope: { type: 'ids', ids: ['failed-id'] },
      exclude_ids: [],
    });
    button(root, 'Clear')!.click();
    expect(review.isCurrent?.()).to.equal(false);
  });

  it('groups closed with server counts, remembers the choice, and returns to the full table', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount();
    await chooseGrouping(view, 'preset');
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    const first = root.querySelector('.group')!;
    expect(first.querySelector('.name')!.textContent).to.equal('Reviews');
    expect(first.querySelector('.meta')!.textContent).to.contain(
      'Pull requests · Last run failed'
    );
    expect(first.querySelector('.right')!.textContent).to.contain('124 flows');
    expect(first.querySelector('.right')!.textContent).to.contain('17 paused');
    expect(button(root, 'Select 124')).to.exist;
    expect(
      first.querySelector('.toggle')!.getAttribute('aria-expanded')
    ).to.equal('false');
    // Counts come from the count call, not from the loaded rows.
    const skeleton = view.shadowRoot!.querySelector<ConsoleRouteSkeleton>(
      'console-route-skeleton'
    )!;
    await waitUntil(() =>
      skeleton.shadowRoot!.querySelector('.count')!.textContent!.includes('427')
    );
    expect(
      skeleton.shadowRoot!.querySelector('.count')!.textContent
    ).to.contain('427 of 431');
    const groupsRead = reads.find((url) => url.pathname.endsWith('/groups'))!;
    expect(groupsRead.searchParams.get('by')).to.equal('preset');
    expect(groupsRead.searchParams.get('limit')).to.equal('50');
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(
      'preset'
    );
    await chooseGrouping(view, '');
    expect(groups(view)).to.equal(null);
    await waitUntil(() => view.shadowRoot!.querySelector('flow-windowed-list'));
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(null);
  });

  it('expands one group in place, pages it, and offers each row only what its state allows', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'state');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const membersRead = reads.find((url) =>
      url.pathname.endsWith('/groups/state/reviews/flows')
    );
    expect(membersRead).to.exist;
    const [enabled, paused, retired] = [...root.querySelectorAll('.member')];
    expect(enabled.querySelector('a.name')!.getAttribute('href')).to.equal(
      '/console/flows/flow-1'
    );
    expect(enabled.querySelector('a.last-run')!.getAttribute('href')).to.equal(
      '/console/flows/executions/run-1'
    );
    expect(enabled.textContent).to.contain('Manual');
    expect(retired.textContent).to.contain('Retired');
    expect(retired.textContent).to.contain('Never run');

    const menuOf = async (row: Element): Promise<string[]> => {
      row.querySelector<HTMLButtonElement>('.menu > button')!.click();
      await groups(view)!.updateComplete;
      const items = [
        ...row.querySelectorAll<HTMLElement>('[role=menuitem]'),
      ].map((item) => item.textContent!.trim());
      expect(getComputedStyle(row).contentVisibility).to.equal('visible');
      expect(getComputedStyle(row.closest('.card')!).overflow).to.equal(
        'visible'
      );
      // Escape closes the menu and returns focus to its button.
      row
        .querySelector('.menu-list')!
        .dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
        );
      await groups(view)!.updateComplete;
      await nextFrame();
      return items;
    };
    expect(await menuOf(enabled)).to.deep.equal([
      'Open flow',
      'Run now',
      'Pause',
      'Retire',
    ]);
    expect(
      root.activeElement ?? groups(view)!.shadowRoot!.activeElement
    ).to.equal(enabled.querySelector('.menu > button'));
    expect(await menuOf(paused)).to.deep.equal([
      'Open flow',
      'Run now',
      'Resume',
      'Retire',
    ]);
    expect(await menuOf(retired)).to.deep.equal(['Open flow', 'Restore']);

    button(root, 'Show more').click();
    await waitUntil(() => root.querySelectorAll('.member').length === 4);
    const next = reads.filter((url) =>
      url.pathname.endsWith('/groups/state/reviews/flows')
    );
    expect(next[next.length - 1].searchParams.get('cursor')).to.equal('50');
  });

  it('selects all matching flows with an exclusion and reviews the frozen list before retiring', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    await waitUntil(() => button(root, 'Select all 427'));
    button(root, 'Select all 427').click();
    await groups(view)!.updateComplete;
    expect(selectedText(root)).to.contain('427 selected');
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const box = root.querySelector<HTMLInputElement>(
      '.member input[type=checkbox]'
    )!;
    expect(box.checked).to.equal(true);
    box.click();
    await groups(view)!.updateComplete;
    expect(selectedText(root)).to.contain('426 selected · 1 excluded');
    button(root, 'Retire').click();
    await waitUntil(() => posts.length === 1);
    const { body } = posts[0];
    expect(body.kind).to.equal('flow');
    expect(body.action).to.equal('retire');
    expect(body.scope).to.deep.equal({
      type: 'query',
      filters: { stats_since: body.scope.filters.stats_since },
      group: null,
    });
    expect(body.exclude_ids).to.deep.equal(['flow-1']);
    const dialog = root.querySelector('work-selection-dialog')!;
    await waitUntil(() =>
      dialog.shadowRoot!.textContent!.includes('Retire these flows.')
    );
  });

  it('selects a whole group, and a filter change drops the selection with a notice', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    button(root, 'Select 124').click();
    await groups(view)!.updateComplete;
    expect(button(root, 'Selected').getAttribute('aria-pressed')).to.equal(
      'true'
    );
    button(root, 'Pause').click();
    await waitUntil(() => posts.length === 1);
    expect(posts[0].body.scope.group).to.deep.equal({
      by: 'preset',
      key: 'reviews',
    });
    expect(posts[0].body.action).to.equal('pause');
    root
      .querySelector('work-selection-dialog')!
      .shadowRoot!.querySelector('sl-dialog')
      ?.hide();

    (view as unknown as { filters: object }).filters = {
      query: 'deploy',
      presets: [],
      statuses: ['paused'],
    };
    await view.updateComplete;
    await groups(view)!.updateComplete;
    expect(root.textContent).to.contain('Filters changed. Select again.');
    expect(selectedText(root)).to.contain('0 selected');
    await waitUntil(() =>
      reads.some((url) => url.searchParams.get('search') === 'deploy')
    );
    const filtered = reads.filter((url) =>
      url.pathname.endsWith('/flows/groups')
    );
    expect(filtered[filtered.length - 1].searchParams.get('state')).to.equal(
      'paused'
    );
  });

  it('shows retired flows only on request and offers Restore for them', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    expect(
      reads.every((url) => url.searchParams.get('state') !== 'retired')
    ).to.equal(true);
    (view as unknown as { filters: object }).filters = {
      query: '',
      presets: [],
      statuses: ['retired'],
    };
    await view.updateComplete;
    const root = groupRoot(view);
    await waitUntil(() =>
      reads.some((url) => url.searchParams.get('state') === 'retired')
    );
    await groups(view)!.updateComplete;
    expect(button(root, 'Restore')).to.exist;
    expect(button(root, 'Retire')).to.equal(undefined);
    expect(root.querySelector('.group .right')!.textContent).to.contain(
      'retired'
    );
  });

  it('uses the same filters and range for groups, rows, counts and selection without reading the table', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    (view as unknown as { filters: object }).filters = {
      query: 'review',
      presets: ['custom'],
      statuses: ['failing', 'scheduled'],
    };
    await view.updateComplete;
    const root = groupRoot(view);
    await waitUntil(() => button(root, 'Select all 427'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member'));
    button(root, 'Select all 427').click();
    await groups(view)!.updateComplete;
    button(root, 'Pause').click();
    await waitUntil(() => posts.length === 1);
    const filters = posts[0].body.scope.filters;
    expect(filters.stats_since).to.match(/^\d{4}-/);
    expect(filters).to.deep.equal({
      search: 'review',
      type: ['custom'],
      status: ['failing', 'scheduled'],
      stats_since: filters.stats_since,
    });
    for (const path of ['/groups', '/count', '/reviews/flows']) {
      const url = reads
        .filter(
          (r) =>
            r.pathname.endsWith(path) &&
            r.searchParams.get('search') === 'review'
        )
        .at(-1)!;
      expect(url.searchParams.getAll('type')).to.eql(['custom']);
      expect(url.searchParams.getAll('status')).to.eql(filters.status);
      expect(url.searchParams.get('stats_since')).to.equal(filters.stats_since);
    }
    expect(
      reads.some(
        (url) =>
          /\/flows(\/summary)?$/.test(url.pathname) &&
          !url.pathname.includes('/groups/')
      )
    ).to.be.false;
  });

  it('restores a filtered group with its original cutoff on Back', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    (view as unknown as { filters: object }).filters = {
      query: 'review',
      presets: ['custom'],
      statuses: ['failing'],
    };
    await view.updateComplete;
    await waitUntil(() => groupRoot(view).querySelector('button.toggle'));
    groupRoot(view).querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => groupRoot(view).querySelector('.member'));
    const since = groups(view)!.filters.stats_since;
    view.remove();
    const back = await fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: true, cache, permissions: ALL, transitioned: true, back: true }}
      ></flows-view>`
    );
    await waitUntil(() => groups(back)?.shadowRoot?.querySelector('.member'));
    expect(groups(back)!.filters).to.include({
      search: 'review',
      stats_since: since,
    });
    expect(groups(back)!.filters.status).to.eql(['failing']);
  });

  it('leaves selection and changes out for a reader', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount(['view_flows']);
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    expect(root.querySelector('.bulk-bar')).to.equal(null);
    expect(root.querySelector('.select-group')).to.equal(null);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    expect(root.querySelector('.member input[type=checkbox]')).to.equal(null);
    const row = root.querySelector('.member')!;
    row.querySelector<HTMLButtonElement>('.menu > button')!.click();
    await groups(view)!.updateComplete;
    expect(
      [...row.querySelectorAll('[role=menuitem]')].map((item) =>
        item.textContent!.trim()
      )
    ).to.deep.equal(['Open flow']);
  });

  it('keeps compact rows on a wide fine pointer', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const name = root.querySelector<HTMLElement>('.member a.name')!;
    expect(name.getBoundingClientRect().height).to.be.below(32);
    expect(
      root.querySelector<HTMLElement>('.select-group')!.getBoundingClientRect()
        .height
    ).to.equal(32);
  });

  it('uses 44 px targets at 390 px', async () => {
    await setViewport({ width: 390, height: 844 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    const select = root.querySelector<HTMLElement>('.select-group')!;
    expect(select.getBoundingClientRect().height).to.be.at.least(44);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    for (const link of root.querySelectorAll<HTMLElement>(
      '.member a.name, .member a.last-run'
    ))
      expect(link.getBoundingClientRect().height).to.be.at.least(44);
    const check = root.querySelector<HTMLElement>('.member .check')!;
    expect(check.getBoundingClientRect().height).to.be.at.least(44);
    expect(check.getBoundingClientRect().width).to.be.at.least(44);
  });

  it('marks a retired row in the table and retires a row through the review', async () => {
    await setViewport({ width: 1440, height: 900 });
    summaries = () => [
      summary(1),
      summary(2, {
        is_enabled: false,
        retired_at: '2026-12-01T00:00:00Z',
      }),
    ];
    const view = await mount();
    await waitUntil(
      () =>
        (
          view.shadowRoot!.querySelector('flow-windowed-list') as
            (HTMLElement & { rows: unknown[] }) | null
        )?.rows.length === 2
    );
    const rows = (view as unknown as { pageRows: Array<{ status: string }> })
      .pageRows;
    expect(rows.map((row) => row.status)).to.deep.equal(['enabled', 'retired']);
    // Only retired rows: the bar offers Restore, never Pause or Resume.
    view.selection.toggle('flow-2');
    await view.updateComplete;
    const bar = view.shadowRoot!.querySelector(
      'list-bulk-bar'
    ) as HTMLElement & {
      actions: Array<{ id: string }>;
    };
    expect(bar.actions.map((action) => action.id)).to.deep.equal(['restore']);
    bar.dispatchEvent(
      new CustomEvent('bulk-action', { detail: { id: 'restore' } })
    );
    await waitUntil(() => posts.length === 1);
    expect(posts[0].body).to.deep.equal({
      kind: 'flow',
      action: 'restore',
      scope: { type: 'ids', ids: ['flow-2'] },
      exclude_ids: [],
    });
    expect(fetchStub.called).to.equal(true);
  });
});
