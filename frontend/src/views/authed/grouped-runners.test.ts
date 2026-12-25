import type { WorkSelectionDialog } from '../../components/work-selection';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { resetRunLocation } from '../../utils/run-location';
import type { RunnerImpactDialog } from '../../components/runner-impact-dialog';
import type { RunnersView } from './runners-view';
import './runners-view';
import './grouped-runners';

const ME = 'user-me';
const OTHER = 'user-other';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const group = (key: string, runners: number, available: number) => ({
  key,
  label: key,
  detail: null,
  runners,
  online: available,
  busy: 0,
  paused: 0,
  available,
  retired: 0,
  flows: 2,
  owners: 1,
});

const record = (i: number, owner = ME) => ({
  id: 'runner-' + i,
  name: 'Runner ' + i,
  status: 'online',
  hostname: 'host-' + i,
  os: 'linux',
  arch: 'amd64',
  labels: ['builds'],
  registered_by_user_id: owner,
  owner_name: owner === ME ? 'Jane Doe' : 'Sam Roe',
  last_heartbeat: new Date().toISOString(),
  paused: false,
  accept_untagged: false,
  concurrency: 2,
  capacity: 2,
  running_count: 0,
  running_execution_ids: [],
  flow_execution_consent: 'ask_me',
  revision: 3,
});

const member = (i: number, owner = ME) => ({
  id: 'runner-' + i,
  name: 'Runner ' + i,
  owner_name: null,
  owner_id: owner,
  status: 'online',
  paused: false,
  retired_at: null,
  capacity: 2,
  concurrency: 2,
  reported_concurrency: null,
  running: 0,
  last_heartbeat: null,
  flow_execution_consent: 'ask_me',
  labels: ['builds'],
  is_owner: owner === ME,
  revision: 3,
  record: record(i, owner),
});

const impact = (overrides: Record<string, unknown> = {}) => ({
  runner_id: 'runner-0',
  revision: 3,
  change: 'retire',
  flows: [
    {
      id: 'flow-1',
      name: 'Nightly build',
      pool: 'builds',
      other_eligible_runners: 0,
      other_accepting_runners: 0,
      queued: 2,
      always_allowed: false,
      effect: 'stranded',
    },
  ],
  hidden_flows: 1,
  only_runner_for: 1,
  running: 1,
  queued: 2,
  active_sessions: 1,
  heartbeat: 'recent',
  last_heartbeat: new Date().toISOString(),
  capacity: {
    configured: 2,
    reported: null,
    effective: 2,
    proposed: null,
    proposed_effective: null,
  },
  consent: { current: 'ask_me', proposed: null, always_allowed: 0 },
  blockers: ['last_eligible_runner'],
  warnings: ['running_work', 'queued_work', 'active_sessions'],
  ...overrides,
});

describe('Runners grouped behind the personal switch', () => {
  let cache: ConsoleReadCache;
  let calls: Array<{ url: URL; init?: RequestInit }>;
  let routes: Array<
    [RegExp, (url: URL, init?: RequestInit) => Response | Promise<Response>]
  >;

  const route = (
    pattern: RegExp,
    handler: (url: URL, init?: RequestInit) => Response | Promise<Response>
  ) => routes.unshift([pattern, handler]);

  let mayRun = true;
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
    routes = [];
    route(/\/runners\/count$/, () =>
      json({ matched: 246, total: 246, pools: 7 })
    );
    route(/\/runners\/groups$/, () =>
      json({
        items: [group('builds', 58, 46), group('releases', 9, 7)],
        next_cursor: null,
      })
    );
    route(/\/runners\/groups\/pool\/builds\/runners$/, (url) => {
      const start = Number(url.searchParams.get('cursor') ?? 0);
      const items = Array.from({ length: start ? 8 : 50 }, (_, i) =>
        member(start + i, start + i === 1 ? OTHER : ME)
      );
      return json({ items, next_cursor: start ? null : '50' });
    });
    route(/\/runners\/[^/]+\/impact$/, () => json(impact()));
    route(/\/runners\/default-pool\/impact$/, (url) =>
      json({
        current: 'auto',
        current_label: 'Any runner',
        proposed: url.searchParams.get('pool') ?? 'auto',
        proposed_label: url.searchParams.get('pool') ?? 'Any runner',
        flows: [{ id: 'flow-9', name: 'Weekly digest', queued: 0 }],
        hidden_flows: 0,
        runners: 0,
        accepting_runners: 0,
        queued: 0,
        warnings: ['no_runner_in_pool'],
        unchanged: false,
      })
    );
    route(/\/(users\/me|auth\/me|profile)/, () =>
      json({
        id: ME,
        permissions: mayRun
          ? ['view_flows', 'execute_flows', 'manage_account']
          : ['view_flows'],
      })
    );
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      calls.push({ url, init });
      for (const [pattern, handler] of routes)
        if (pattern.test(url.pathname)) return handler(url, init);
      return json([]);
    });
  });

  afterEach(() => {
    mayRun = true;
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
    resetRunLocation();
    history.replaceState(history.state, '', location.pathname);
  });

  const mount = (
    enabled: boolean,
    permissions: string[] | null = ['view_flows', 'execute_flows']
  ) =>
    fixture<RunnersView>(
      html`<runners-view
        .consoleSession=${{ enabled, cache, permissions, transitioned: true }}
      ></runners-view>`
    );

  const page = (view: RunnersView) =>
    view.shadowRoot!.querySelector('console-runners-page');

  const ready = async (view: RunnersView): Promise<ShadowRoot> => {
    await waitUntil(
      () => page(view)?.shadowRoot?.querySelector('.group .name'),
      'groups render',
      { timeout: 4000 }
    );
    return page(view)!.shadowRoot!;
  };

  const button = (root: ParentNode, text: string) =>
    [...root.querySelectorAll<HTMLButtonElement>('button')].find(
      (node) => node.textContent!.trim() === text
    );

  for (const [edition, shown] of [
    ['cloud', true],
    ['oss', false],
  ] as const)
    it(`${shown ? 'shows' : 'hides'} hosted minutes on the ${edition} edition`, async () => {
      route(/\/account\/details$/, () =>
        json({ hosted_minutes_remaining: 412 })
      );
      // The edition can arrive after the page has rendered.
      let answer = () => {};
      const waiting = new Promise<void>((resolve) => (answer = resolve));
      route(/\/features$/, async () => {
        await waiting;
        return json({ edition, features: {} });
      });
      const root = await ready(await mount(true));
      await waitUntil(() => root.querySelector('.hosted-row'));
      answer();
      if (shown) {
        await new Promise((resolve) => setTimeout(resolve, 50));
        expect(root.textContent).to.contain('412 hosted minutes left');
      } else {
        await waitUntil(() => !root.querySelector('.hosted-row'));
        expect(root.textContent).to.not.contain('Preloop hosted');
        expect(root.textContent).to.not.contain('minutes');
      }
    });

  const openBuilds = async (root: ShadowRoot) => {
    root.querySelector<HTMLButtonElement>('.group .toggle')!.click();
    await waitUntil(
      () => root.querySelectorAll('.member.runner').length === 50,
      'members',
      {
        timeout: 4000,
      }
    );
  };

  const dialog = (root: ShadowRoot) =>
    root.querySelector('runner-impact-dialog') as RunnerImpactDialog;

  const menuItem = async (root: ShadowRoot, runner: string, label: string) => {
    const trigger = root.querySelector<HTMLButtonElement>(
      `[data-anchor="menu:runner:${runner}"] button`
    )!;
    trigger.click();
    await waitUntil(() => root.querySelector('.menu-list'));
    expect(
      getComputedStyle(trigger.closest('.member')!).contentVisibility
    ).to.equal('visible');
    expect(getComputedStyle(trigger.closest('.card')!).overflow).to.equal(
      'visible'
    );
    return {
      trigger,
      item: [
        ...root.querySelectorAll<HTMLElement>('.menu-list [role=menuitem]'),
      ].find((node) => node.textContent!.trim() === label),
    };
  };

  it('invalidates the frozen review when selection changes and retries only failed ids', async () => {
    const view = await mount(true);
    const root = await ready(view);
    await openBuilds(root);
    const checkbox = root.querySelector<HTMLInputElement>(
      '.member.runner input[type=checkbox]'
    )!;
    // Rows render before the profile says who owns them. A click on a box
    // that is still disabled selects nothing.
    await waitUntil(() => !checkbox.disabled, 'ownership resolves');
    checkbox.click();
    await waitUntil(() => button(root, 'Pause'));
    const dialog = root.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    )!;
    const open = sinon.stub(dialog, 'open');
    button(root, 'Pause')!.click();
    const [review] = open.firstCall.args;
    expect(review.isCurrent?.()).to.equal(true);
    expect(review.retry(['failed-id'])).to.deep.equal({
      kind: 'runner',
      action: 'pause',
      scope: { type: 'ids', ids: ['failed-id'] },
      exclude_ids: [],
    });
    button(root, 'Clear')!.click();
    expect(review.isCurrent?.()).to.equal(false);
  });

  it('keeps the legacy table when the switch is off', async () => {
    const view = await mount(false);
    await waitUntil(() =>
      calls.some(({ url }) => url.pathname.endsWith('/runners'))
    );
    expect(page(view)).to.equal(null);
    expect(
      calls.some(({ url }) => url.pathname.endsWith('/runners/groups'))
    ).to.equal(false);
  });

  it('draws what follows the list once the list has its height', async () => {
    const held = Promise.withResolvers<Response>();
    route(/\/runners\/groups$/, () => held.promise);
    const view = await mount(true);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('runner-compliance')
    );
    const after =
      page(view)!.shadowRoot!.querySelector<HTMLElement>('runner-compliance')!;
    expect(getComputedStyle(after).display).to.equal('none');
    held.resolve(json({ items: [group('builds', 58, 46)], next_cursor: null }));
    await ready(view);
    await waitUntil(() => getComputedStyle(after).display !== 'none');
  });

  it('shows closed pools with counts from the count call', async () => {
    const view = await mount(true);
    const root = await ready(view);
    const names = [...root.querySelectorAll('.group .name')].map(
      (n) => n.textContent
    );
    expect(names).to.deep.equal(['builds', 'releases']);
    for (const toggle of root.querySelectorAll('.group .toggle'))
      expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    await waitUntil(() =>
      root.querySelector('.count')!.textContent!.includes('246')
    );
    expect(root.querySelector('.count')!.textContent!.trim()).to.equal(
      '246 runners · 7 pools'
    );
    const groups = calls.find(({ url }) =>
      url.pathname.endsWith('/runners/groups')
    )!;
    expect(groups.url.searchParams.get('by')).to.equal('pool');
    expect(root.querySelector('.group .meta')!.textContent).to.contain(
      '2 flows'
    );
    // The header (with the frame's tabs) sits on the routed element.
    const add = view.shadowRoot!.querySelector<HTMLElement>(
      'view-header .add-runner'
    )!;
    expect(add.textContent!.trim()).to.equal('Add runner');
    add.click();
    await waitUntil(() => root.querySelector('sl-dialog.add-runner[open]'));
    expect(root.querySelector('.command code')!.textContent).to.contain(
      '--flow-execution-consent ask_me'
    );
    const name = root.querySelector<HTMLInputElement>(
      '.add-runner input[placeholder="Host name"]'
    )!;
    name.value = "Team's host";
    name.dispatchEvent(new Event('input'));
    await waitUntil(() =>
      root
        .querySelector('.command code')
        ?.textContent?.includes("--name 'Team'\\''s host'")
    );
    expect(button(root, 'Default pool')).to.exist;
  });

  it('opens a pool in place with 50 full runner rows and Show more', async () => {
    const view = await mount(true);
    const root = await ready(view);
    await openBuilds(root);
    const read = calls.find(({ url }) =>
      url.pathname.endsWith('/runners/groups/pool/builds/runners')
    )!;
    expect(read.url.searchParams.get('limit')).to.equal('50');
    expect(read.url.searchParams.get('detail')).to.equal('true');
    button(root, 'Show more')!.click();
    await waitUntil(
      () => root.querySelectorAll('.member.runner').length === 58
    );
  });

  it('offers retire only to the owner and keeps the legacy controls', async () => {
    const view = await mount(true);
    const root = await ready(view);
    await waitUntil(() =>
      calls.some(({ url }) => /users\/me|auth\/me|profile/.test(url.pathname))
    );
    await openBuilds(root);
    const theirs = root.querySelector<HTMLInputElement>(
      '[data-runner-id="runner-1"] input[type=checkbox]'
    )!;
    expect(theirs.disabled).to.equal(true);
    const mine = await menuItem(root, 'runner-0', 'Retire');
    expect(mine.item, 'owner sees Retire').to.exist;
    const labels = [...root.querySelectorAll('.menu-list [role=menuitem]')].map(
      (n) => n.textContent!.trim()
    );
    expect(labels).to.include.members([
      'Pause',
      'Untagged jobs: off',
      'New session',
      'Change slots',
      'Rotate token',
      'Delete',
    ]);
    expect(labels[labels.length - 1]).to.equal('Delete');
    mine.trigger.click();
    const other = await menuItem(root, 'runner-1', 'Retire');
    expect(other.item, 'non-owner has no Retire').to.equal(undefined);
  });

  it('blocks retiring the last eligible runner and names the work', async () => {
    const view = await mount(true);
    const root = await ready(view);
    await openBuilds(root);
    const { trigger, item } = await menuItem(root, 'runner-0', 'Retire');
    item!.click();
    const impactRoot = () => dialog(root).shadowRoot!;
    await waitUntil(() => impactRoot().querySelector('.items'), 'impact', {
      timeout: 4000,
    });
    const text = impactRoot().textContent!;
    expect(text).to.contain(
      'Running work finishes first. This runner will no longer accept new jobs.'
    );
    expect(text).to.contain('Move or pause affected flows first.');
    expect(text).to.contain('No other runner');
    expect(text).to.contain('1 more flow outside your access.');
    expect(text).to.contain('1 live session');
    const confirm = button(impactRoot(), 'Retire runner')!;
    expect(confirm.disabled).to.equal(true);
    expect(
      calls.some(
        ({ url, init }) =>
          url.pathname.endsWith('/retire') && init?.method === 'POST'
      )
    ).to.equal(false);
    // Closing returns focus to the row menu trigger.
    dialog(root).close();
    await waitUntil(
      () => {
        let active = document.activeElement as Element | null;
        while (active?.shadowRoot?.activeElement)
          active = active.shadowRoot.activeElement;
        return active === trigger;
      },
      'focus returns',
      { timeout: 4000 }
    );
  });

  it('sends the revision shown in a single retirement preview', async () => {
    route(/\/runners\/runner-0\/impact$/, () =>
      json(impact({ revision: 7, blockers: [], flows: [], only_runner_for: 0 }))
    );
    route(/\/runners\/runner-0\/retire$/, () => json(record(0, ME)));
    const root = await ready(await mount(true));
    await openBuilds(root);
    (await menuItem(root, 'runner-0', 'Retire')).item!.click();
    const confirm = () => button(dialog(root).shadowRoot!, 'Retire runner');
    await waitUntil(() => confirm()?.disabled === false);
    confirm()!.click();
    const write = () =>
      calls.find(({ url }) => url.pathname.endsWith('/retire'));
    await waitUntil(() => !!write());
    expect(write()?.init?.method).to.equal('POST');
    expect(JSON.parse(String(write()?.init?.body))).to.deep.equal({
      expected_revision: 7,
    });
  });

  it('previews consent and reads again when the runner changed', async () => {
    let patches = 0;
    route(/\/runners\/runner-0\/consent$/, (_url, init) => {
      patches++;
      const body = JSON.parse(String(init?.body));
      expect(body.expected_revision).to.equal(3);
      return patches === 1
        ? json(
            {
              detail: {
                code: 'runner_changed',
                message: 'This runner changed. Review the impact again.',
              },
            },
            409
          )
        : json({ ...record(0), flow_execution_consent: 'never' });
    });
    route(/\/runners\/runner-0\/impact$/, (url) =>
      json(
        impact({
          change: 'consent',
          blockers: [],
          warnings: [],
          consent: {
            current: 'ask_me',
            proposed: url.searchParams.get('consent'),
            always_allowed: 0,
          },
          flows: [
            {
              id: 'flow-1',
              name: 'Nightly build',
              pool: 'builds',
              other_eligible_runners: 1,
              other_accepting_runners: 1,
              queued: 0,
              always_allowed: false,
              effect: 'moves',
            },
          ],
        })
      )
    );
    const view = await mount(true);
    const runners = page(view) ?? (await ready(view), page(view)!);
    const root = runners.shadowRoot!;
    await waitUntil(() => root.querySelector('.group .name'));
    await openBuilds(root);
    // The legacy consent control raises consent-change; the page previews it.
    (
      runners as unknown as {
        setConsent: (row: unknown, value: string) => Promise<void>;
      }
    ).setConsent(record(0), 'never');
    const impactRoot = () => dialog(root).shadowRoot!;
    await waitUntil(() => impactRoot().querySelector('.items'));
    expect(
      calls.some(
        ({ url }) =>
          url.pathname.endsWith('/runner-0/impact') &&
          url.searchParams.get('change') === 'consent' &&
          url.searchParams.get('consent') === 'never'
      )
    ).to.equal(true);
    expect(impactRoot().textContent).to.contain(
      'This runner can accept work from the listed flows under this consent.'
    );
    button(impactRoot(), 'Change consent')!.click();
    await waitUntil(() =>
      impactRoot().textContent!.includes(
        'This runner changed. Review the impact again.'
      )
    );
    await waitUntil(() => impactRoot().querySelector('.items'));
    button(impactRoot(), 'Change consent')!.click();
    await waitUntil(() => impactRoot().querySelector('.receipt'));
    expect(patches).to.equal(2);
  });

  it('names the flows inheriting the default pool before it changes', async () => {
    const view = await mount(true);
    const runners = page(view) ?? (await ready(view), page(view)!);
    const root = runners.shadowRoot!;
    await waitUntil(() => root.querySelector('.group .name'));
    (
      runners as unknown as {
        handleDefaultPoolChange: (e: CustomEvent) => Promise<void>;
      }
    ).handleDefaultPoolChange(
      new CustomEvent('pool-change', { detail: { value: 'gpu' } })
    );
    const impactRoot = () => dialog(root).shadowRoot!;
    await waitUntil(() => impactRoot().querySelector('.items'));
    const text = impactRoot().textContent!;
    expect(text).to.contain('Weekly digest');
    expect(text).to.contain(
      'No runner serves this pool yet. These flows will wait.'
    );
    expect(
      calls.some(
        ({ url, init }) =>
          url.pathname.includes('/account') &&
          init?.method &&
          init.method !== 'GET'
      )
    ).to.equal(false);
  });

  it('keeps groups and retries a failed member read in place', async () => {
    let fail = true;
    route(/\/runners\/groups\/pool\/builds\/runners$/, () =>
      fail
        ? json({ detail: 'down' }, 503)
        : json({ items: [member(0)], next_cursor: null })
    );
    const view = await mount(true);
    const root = await ready(view);
    root.querySelector<HTMLButtonElement>('.group .toggle')!.click();
    await waitUntil(() =>
      root.textContent!.includes('Could not load the runners of this group.')
    );
    expect(root.querySelectorAll('.group .name').length).to.equal(2);
    fail = false;
    button(root.querySelector('.member-notice')!, 'Retry')!.click();
    await waitUntil(() => root.querySelectorAll('.member.runner').length === 1);
  });

  it('shows no management for a reader without execute_flows', async () => {
    mayRun = false;
    const view = await mount(true, ['view_flows']);
    const root = await ready(view);
    expect(view.shadowRoot!.querySelector('view-header .add-runner')).to.equal(
      null
    );
    await openBuilds(root);
    expect(root.querySelector('.member.runner input[type=checkbox]')).to.equal(
      null
    );
    // Asking for grants would only record a refusal against them.
    expect(
      calls.some(({ url }) => url.pathname.includes('/runner-flow-grants'))
    ).to.equal(false);
  });

  describe('after live updates were away', () => {
    beforeEach(startLive);
    afterEach(endLive);

    it('reads the groups, the open group and the count again', async () => {
      const view = await mount(true);
      const root = await ready(view);
      await openBuilds(root);
      dropLive();
      route(/\/runners\/count$/, () =>
        json({ matched: 247, total: 247, pools: 7 })
      );
      route(/\/runners\/groups$/, () =>
        json({ items: [group('builds', 59, 1)], next_cursor: null })
      );
      route(/\/runners\/groups\/pool\/builds\/runners$/, () =>
        json({
          items: [{ ...member(0), record: { ...record(0), name: 'Renamed' } }],
          next_cursor: null,
        })
      );
      returnLive();
      await waitUntil(
        () => root.querySelectorAll('.member.runner').length === 1
      );
      expect(root.querySelector('.member.runner')!.textContent).to.contain(
        'Renamed'
      );
      await waitUntil(() => root.querySelectorAll('.group').length === 1);
      await waitUntil(() =>
        root.querySelector('.count')!.textContent!.includes('247')
      );
      expect(
        calls.some(({ url }) => /\/v1\/runners$/.test(url.pathname)),
        'the flat list is not shown here'
      ).to.equal(false);
    });

    it('runs after a group read that is still under way', async () => {
      const view = await mount(true);
      const root = await ready(view);
      const slow = Promise.withResolvers<Response>();
      let reads = 0;
      route(/\/runners\/groups\/pool\/builds\/runners$/, () =>
        reads++
          ? json({ items: [member(0), member(2)], next_cursor: null })
          : slow.promise
      );
      root.querySelector<HTMLButtonElement>('.group .toggle')!.click();
      await waitUntil(() => reads === 1);
      dropLive();
      returnLive();
      await waitUntil(
        () =>
          calls.filter(({ url }) => url.pathname.endsWith('/runners/groups'))
            .length === 2
      );
      expect(reads, 'no second read beside the first').to.equal(1);
      slow.resolve(json({ items: [member(0)], next_cursor: null }));
      await waitUntil(
        () => root.querySelectorAll('.member.runner').length === 2
      );
      expect(reads).to.equal(2);
    });

    it('reads again after every gap', async () => {
      const view = await mount(true);
      const root = await ready(view);
      await openBuilds(root);
      const names = () =>
        [...root.querySelectorAll('.group .name')].map(
          (node) => node.textContent
        );
      for (const round of [1, 2, 3]) {
        route(/\/runners\/groups$/, () =>
          json({
            items: [group('builds', 59, 1), group(`new-${round}`, 1, 1)],
            next_cursor: null,
          })
        );
        route(/\/runners\/groups\/pool\/builds\/runners$/, () =>
          json({
            items: [
              {
                ...member(0),
                record: { ...record(0), name: `Renamed ${round}` },
              },
            ],
            next_cursor: null,
          })
        );
        dropLive();
        returnLive();
        await waitUntil(
          () => names().includes(`new-${round}`),
          `groups after gap ${round}`
        );
        await waitUntil(
          () => root.textContent!.includes(`Renamed ${round}`),
          `the open group after gap ${round}`
        );
      }
    });

    it('reads once more when a gap ends during the read for another', async () => {
      const view = await mount(true);
      const root = await ready(view);
      const slow = Promise.withResolvers<Response>();
      let reads = 0;
      route(/\/runners\/groups$/, () =>
        ++reads === 1
          ? slow.promise
          : json({ items: [group('newest', 1, 1)], next_cursor: null })
      );
      dropLive();
      returnLive();
      await waitUntil(() => reads === 1);
      dropLive();
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(reads, 'no second read beside the first').to.equal(1);
      slow.resolve(json({ items: [group('older', 1, 1)], next_cursor: null }));
      await waitUntil(() => root.textContent!.includes('newest'));
      expect(reads).to.equal(2);
    });

    it('reads the Classic table again after every gap', async () => {
      let rows = [record(0)];
      route(/\/v1\/runners$/, () => json(rows));
      const view = await mount(false);
      await waitUntil(() => view['runners'].length === 1);
      for (const name of ['first', 'second', 'third']) {
        rows = [{ ...record(0), name }];
        dropLive();
        returnLive();
        await waitUntil(() => view['runners'][0].name === name, name);
      }
    });

    it('waits for the first load of the Classic table', async () => {
      const first = Promise.withResolvers<Response>();
      let reads = 0;
      route(/\/v1\/runners$/, () =>
        reads++ ? json([record(0), record(2)]) : first.promise
      );
      const view = await mount(false);
      await waitUntil(() => reads === 1);
      dropLive();
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(reads).to.equal(1);
      first.resolve(json([record(0)]));
      await waitUntil(() => view['runners'].length === 2);
      expect(reads).to.equal(2);
    });
  });

  it('explains no access', async () => {
    const view = await mount(true, []);
    await waitUntil(() =>
      page(view)?.shadowRoot?.querySelector('[role=alert]')
    );
    expect(page(view)!.shadowRoot!.textContent).to.contain(
      'You cannot see this pool.'
    );
    expect(
      calls.some(({ url }) => url.pathname.endsWith('/runners/groups'))
    ).to.equal(false);
  });

  it('reads groups, members and the count again after live updates return', async () => {
    startLive();
    try {
      const view = await mount(true);
      const root = await ready(view);
      await waitUntil(() =>
        root.querySelector('.count')!.textContent!.includes('246')
      );
      await openBuilds(root);
      route(/\/runners\/count$/, () =>
        json({ matched: 247, total: 247, pools: 8 })
      );
      route(/\/runners\/groups$/, () =>
        json({
          items: [
            group('builds', 59, 46),
            group('releases', 9, 7),
            group('gpu', 1, 1),
          ],
          next_cursor: null,
        })
      );
      route(/\/runners\/groups\/pool\/builds\/runners$/, () =>
        json({
          items: [
            {
              ...member(0),
              name: 'Runner 0 after the gap',
              status: 'offline',
              record: {
                ...record(0),
                name: 'Runner 0 after the gap',
                status: 'offline',
              },
            },
            ...Array.from({ length: 49 }, (_, i) => member(i + 1)),
          ],
          next_cursor: '50',
        })
      );
      dropLive();
      returnLive();
      await waitUntil(() =>
        root.querySelector('.count')!.textContent!.includes('247')
      );
      await waitUntil(() =>
        [...root.querySelectorAll('.group .name')].some(
          (node) => node.textContent === 'gpu'
        )
      );
      await waitUntil(() =>
        root.textContent!.includes('Runner 0 after the gap')
      );
    } finally {
      endLive();
    }
  });
});
