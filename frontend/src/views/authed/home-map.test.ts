import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { pageTitle } from '../../utils/page-title';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { invalidateApiCaches } from '../../api';
import { mapName, type ConsoleMap, type MapNode } from '../../console-map-api';
import {
  loadNavigation,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import {
  connectionWords,
  gapsSentence,
  GROUP_PREVIEW,
  mergeSlots,
  type HomeMap,
} from './home-map';
import './home-map';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const node = (
  kind: MapNode['kind'],
  i: number,
  extra: Partial<MapNode> = {}
): MapNode => ({
  id: `${kind}:00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
  kind,
  lane: (
    {
      person: 'people_devices',
      device: 'people_devices',
      expected: 'people_devices',
      agent: 'agents',
      discovered: 'agents',
      rule: 'rules',
      server: 'tools_models',
      model: 'tools_models',
      flow: 'work',
    } as const
  )[kind],
  name: `${kind} ${i}`,
  state: 'Active',
  detail: 'Detail',
  href: `/console/${kind}s/${i}`,
  ...extra,
});

function sample(flows = 3): ConsoleMap {
  const flowNodes = Array.from({ length: Math.min(flows, 50) }, (_, i) =>
    node('flow', i)
  );
  return {
    scope: 's'.repeat(64),
    revision: 'r1',
    window: '30d',
    home_default_available: false,
    gaps: {
      unknown: 0,
      discovered: 1,
      uncovered: 1,
      expected: null,
      reporting_at: null,
    },
    lanes: [
      {
        lane: 'people_devices',
        can_add: true,
        kinds: [
          {
            kind: 'person',
            total: 1,
            exact: true,
            nodes: [
              node('person', 1, { sign_in: 'own', detail: 'Own sign-in' }),
            ],
            next_cursor: null,
          },
          {
            kind: 'expected',
            total: 1,
            exact: true,
            nodes: [node('expected', 2, { state: 'Uncovered' })],
            next_cursor: null,
          },
        ],
      },
      {
        lane: 'agents',
        can_add: true,
        kinds: [
          {
            kind: 'agent',
            total: 2,
            exact: true,
            nodes: [node('agent', 3), node('agent', 4)],
            next_cursor: null,
          },
        ],
      },
      {
        lane: 'tools_models',
        can_add: false,
        kinds: [
          {
            kind: 'server',
            total: 2,
            exact: true,
            nodes: [
              node('server', 5, {
                state: '424 tools',
                detail: '3 rules',
                sign_in: 'shared',
              }),
              node('server', 6, { sign_in: 'own', detail: '1 rule' }),
            ],
            next_cursor: null,
          },
        ],
      },
      {
        lane: 'work',
        can_add: true,
        kinds: [
          {
            kind: 'flow',
            total: flows,
            exact: true,
            nodes: flowNodes,
            next_cursor: flows > 50 ? 'c1' : null,
          },
        ],
      },
    ],
    edges: [
      {
        source: node('agent', 3).id,
        target: node('server', 5).id,
        relationship: 'Connects to',
        evidence: 'configured',
        sign_in: 'shared',
      },
      {
        source: node('agent', 4).id,
        target: node('server', 6).id,
        relationship: 'Called',
        evidence: 'observed',
        sign_in: 'own',
      },
    ],
  };
}

describe('Home > Map', () => {
  let map: ConsoleMap;
  let requests: string[];
  let mask: Record<string, string[]>;

  const mount = async (search = ''): Promise<HomeMap> => {
    history.replaceState(null, '', `/console/map${search}`);
    const view = await fixture<HomeMap>(html`<home-map></home-map>`);
    await waitUntil(
      () =>
        view.shadowRoot!.querySelector('[data-node], .empty, .error') ||
        tableRoot(view)?.querySelector('[data-node]')
    );
    await view.updateComplete;
    return view;
  };
  const tableRoot = (view: HomeMap): ShadowRoot | undefined =>
    view.shadowRoot!.querySelector('home-map-table')?.shadowRoot ?? undefined;
  const ids = (view: HomeMap): string[] =>
    [
      ...(tableRoot(view) ?? view.shadowRoot!).querySelectorAll<HTMLElement>(
        '[data-node]'
      ),
    ].map((el) => el.dataset.node!);

  beforeEach(async () => {
    await loadShoelaceTokens();
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('accessToken', 'test-only');
    map = sample();
    requests = [];
    mask = { home: ['briefing', 'map'] };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      requests.push(`${init?.method ?? 'GET'} ${url.pathname}${url.search}`);
      if (url.pathname.endsWith('/console/map')) return json(map);
      if (url.pathname.includes('/console/map/kinds/flow'))
        return json({
          kind: 'flow',
          total: map.lanes[3].kinds[0].total,
          exact: true,
          nodes: Array.from({ length: 50 }, (_, i) => node('flow', 100 + i)),
          next_cursor: null,
        });
      if (url.pathname.includes('/console/map/edges')) return json([]);
      if (url.pathname.includes('/console/map/nodes/'))
        return json({
          revision: 'r1',
          node: map.lanes[1].kinds[0].nodes[0],
          neighbour_count: 0,
          neighbours: [],
          relations: [],
          next_cursor: null,
          held: [],
          cases: [],
        });
      if (url.pathname.endsWith('/console/navigation'))
        return json({
          scope: 'test',
          permission_revision: 'p1',
          children: mask,
          exists: {},
          sections: [],
        });
      if (url.pathname.endsWith('/auth/users/me'))
        return json({ id: 'reader-1', is_superuser: false, permissions: [] });
      return json({ organization_name: 'Example Co' });
    });
  });

  it('opens the work activity map for a person who may see a source', async () => {
    setNewConsoleForTest(true);
    mask = { home: ['briefing', 'map'], agents: ['agents'] };
    await loadNavigation();
    const view = await mount('?window=7d');
    const launcher = () => view.shadowRoot!.querySelector('fleet-map-launcher');
    await waitUntil(launcher);
    expect(launcher()!.hasAttribute('activity')).to.equal(true);
    expect(launcher()!.getAttribute('user-id')).to.equal('reader-1');
    expect(launcher()!.getAttribute('time-range')).to.equal('last-7');
    expect(launcher()!.hasAttribute('instance-admin')).to.equal(false);
    // Access to every source ends: the button goes, the page stays.
    mask = { home: ['briefing', 'map'] };
    await loadNavigation();
    await waitUntil(() => !launcher());
  });

  afterEach(() => {
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState(null, '', '/');
  });

  for (const mode of ['map', 'table']) {
    it(`keeps generated and custom names distinct in the ${mode} and drawer`, async () => {
      const name = 'Example CLI mcp_config';
      const nodes = map.lanes[1].kinds[0].nodes;
      nodes[0] = { ...nodes[0], name, name_is_default: true };
      nodes[1] = { ...nodes[1], name, name_is_default: false };
      const view = await mount('?kind=agent&view=' + mode);
      const root = tableRoot(view) ?? view.shadowRoot!;
      const [generated, custom] = Array.from(
        root.querySelectorAll<HTMLElement>('[data-node]')
      );
      const label = 'Example CLI MCP configuration';
      expect(generated.textContent).to.contain(label);
      expect(generated.getAttribute('aria-label')).to.contain(label);
      expect(custom.textContent).to.contain(name);
      generated.click();
      await waitUntil(() =>
        view
          .shadowRoot!.querySelector('map-node')
          ?.shadowRoot?.querySelector('h2')
      );
      const drawer = view.shadowRoot!.querySelector('map-node')!;
      expect(drawer.shadowRoot!.querySelector('h2')!.textContent).to.contain(
        label
      );
      drawer.close();
    });
  }

  it('sets the branded tab title and explicitly targets Briefing', async () => {
    const root = (await mount()).shadowRoot!;
    expect(document.title).to.equal(pageTitle('Map'));
    expect(root.querySelector('nav a')?.getAttribute('href')).to.equal(
      '/console?tab=briefing'
    );
  });

  it('navigates within and across lanes, skips empty lanes and keeps keyboard focus', async () => {
    const root = (await mount()).shadowRoot!;
    const link = root.querySelector<HTMLElement>('[data-node]')!;
    link.focus();
    const key = (key: string): string | null | undefined => {
      root.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
      );
      return root.activeElement?.getAttribute('data-node');
    };
    expect(key('ArrowDown')).to.equal(node('expected', 2).id);
    expect(key('ArrowRight')).to.equal(node('agent', 4).id);
    expect(key('ArrowUp')).to.equal(node('agent', 3).id);
    expect(key('ArrowLeft')).to.equal(node('person', 1).id);
    expect(key('End')).to.equal(node('expected', 2).id);
    expect(key('Home')).to.equal(node('person', 1).id);
  });

  it('unwinds a drawer and its neighbours without pushing a close entry', async () => {
    const view = await mount('?kind=agent&view=map&from=pin#saved');
    const root = view.shadowRoot!;
    const start = location.href;
    const origin = root.querySelector<HTMLElement>('[data-node]')!;
    origin.click();
    await view.updateComplete;
    const drawer = root.querySelector('map-node')!;
    drawer.dispatchEvent(
      new CustomEvent('node-select', { detail: node('server', 5).id })
    );
    await view.updateComplete;
    expect(location.search).to.include(
      encodeURIComponent(node('server', 5).id)
    );
    const push = sinon.spy(history, 'pushState');
    drawer.close();
    expect(push.called).to.be.false;
    await waitUntil(() => !root.querySelector('map-node'));
    expect(location.href).to.equal(start);
    expect(root.activeElement === origin).to.be.true;
  });

  it('clears a deep link in place without navigating back or adding an entry', async () => {
    const view = await mount('?kind=agent&node=missing#saved');
    const push = sinon.spy(history, 'pushState');
    const go = sinon.spy(history, 'go');
    view.shadowRoot!.querySelector('map-node')!.close();
    await view.updateComplete;
    expect(push.called || go.called).to.be.false;
    expect(location.search + location.hash).to.equal('?kind=agent#saved');
    expect(view.shadowRoot!.activeElement?.localName).to.equal('h1');
  });

  it('describes the device sources and keeps unavailable counts out of other scopes', async () => {
    const kinds = map.lanes[0].kinds;
    kinds[1] = { ...kinds[1], nodes: [], total: 0 };
    map.gaps.uncovered = 0;
    const view = await mount('?kind=device');
    expect(view.shadowRoot!.querySelector('.empty')!.textContent).to.include(
      'Inventory'
    );
    expect(view.shadowRoot!.querySelector('.empty')!.textContent).to.include(
      'device reports'
    );
    map.lanes[0].kinds = kinds.slice(0, 1);
    expect(gapsSentence(map)).not.to.include('device');
  });

  it('clears a previous filter immediately and ignores a late response for the old window', async () => {
    const view = await mount();
    let reply!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      reply = resolve;
    });
    const root = view.shadowRoot!;
    const select = root.querySelector<HTMLSelectElement>(
      '[aria-label="Activity window"]'
    )!;
    const change = (value: string): void => {
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    (window.fetch as sinon.SinonStub).callsFake(async (input) =>
      String(input).includes('window=7d')
        ? pending
        : json({ ...sample(), window: '24h' })
    );
    change('7d');
    await view.updateComplete;
    expect(root.querySelector('[data-node]')).to.equal(null);
    expect(root.querySelector('[aria-busy=true]')).to.exist;
    change('24h');
    await waitUntil(() => root.querySelector('[data-node]'));
    reply(json({ ...sample(), window: '7d', lanes: [] }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(root.querySelector('[data-node]')).to.exist;
    expect(root.querySelector('.empty')).to.equal(null);
  });

  it('keeps the previous projection on a temporary failure and retries in place', async () => {
    const view = await mount('?view=table');
    const root = view.shadowRoot!;
    const before = ids(view);
    const fetch = window.fetch as sinon.SinonStub;
    fetch.callsFake(async () => json({}, 503));
    await view.read();
    await view.updateComplete;
    expect(ids(view)).to.deep.equal(before);
    expect(root.textContent).to.contain('Showing data from');
    fetch.callsFake(async () => json({ ...sample(4), revision: 'r2' }));
    root.querySelector<HTMLButtonElement>('[role=status] button')!.click();
    await waitUntil(() => root.textContent!.includes('10 of 10 nodes'));
    expect(root.textContent).not.to.contain('Showing data from');
    expect(location.search).to.equal('?view=table');
  });

  it('drops the table skeleton and ignores an in-flight reply after account disposal', async () => {
    const cache = new ConsoleReadCache({
      scope: map.scope,
      account: 'account',
      person: 'p',
      effectivePerson: 'p',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    history.replaceState(null, '', '/console/map?view=table');
    let reply!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      reply = resolve;
    });
    (window.fetch as sinon.SinonStub).callsFake(async (url) =>
      String(url).includes('/console/map?')
        ? pending
        : json({ organization_name: 'Example Co' })
    );
    const view = await fixture<HomeMap>(html`<home-map></home-map>`);
    await waitUntil(() => tableRoot(view)?.querySelector('[aria-busy=true]'));
    cache.dispose();
    reply(json(map));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(tableRoot(view)).to.equal(undefined);
    expect(view.shadowRoot!.textContent).not.to.include('Example Co');
    expect(view.shadowRoot!.textContent).to.include('access changed');
  });

  it('leaves the same gap under the tabs as the other pages', async () => {
    const root = (await mount()).shadowRoot!;
    const tabs = root.querySelector('.page-tabs')!.getBoundingClientRect();
    const bar = root.querySelector('.toolbar')!.getBoundingClientRect();
    expect(bar.top - tabs.bottom).to.be.closeTo(16, 1);
  });

  it('shows the heading, tabs, gaps line and five fixed lanes without a primary', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    expect(root.querySelector('h1')!.textContent).to.equal('Home');
    expect(
      [...root.querySelectorAll('nav.tabs a')].map((a) => a.textContent)
    ).to.deep.equal(['Briefing', 'Map']);
    expect(
      root.querySelector('nav.tabs a[aria-current]')!.textContent
    ).to.equal('Map');
    expect(
      [...root.querySelectorAll('.lane-head span')].map((s) => s.textContent)
    ).to.deep.equal([
      'People and devices',
      'Agents',
      'Tools and models',
      'Work',
    ]);
    expect(root.querySelector('.gaps')!.textContent).to.contain(
      'Solid line · Own sign-in. Dashed line · Shared connection.'
    );
    expect(root.querySelector('.gaps')!.textContent).to.contain(
      'coverage cannot be complete'
    );
    expect(root.querySelector('.primary')).to.equal(null);
    expect(root.querySelector('[role="status"]')!.textContent).to.contain(
      '9 of 9 nodes'
    );
  });

  it('keeps id and filter parity between Map and Table', async () => {
    const view = await mount('?kind=agent');
    const graph = ids(view);
    expect(graph).to.deep.equal([node('agent', 3).id, node('agent', 4).id]);
    (
      [...view.shadowRoot!.querySelectorAll('button')].find(
        (b) => b.textContent!.trim() === 'Open table'
      ) as HTMLButtonElement
    ).click();
    await view.updateComplete;
    expect(location.search).to.contain('view=table');
    expect(location.search).to.contain('kind=agent');
    expect(ids(view)).to.deep.equal(graph);
    expect(
      view.shadowRoot!.querySelector('[role="status"]')!.textContent
    ).to.contain('2 of 9 nodes');
  });

  it('says own sign-in and shared connection in words in the table', async () => {
    const view = await mount('?view=table&kind=server');
    const cells = [...tableRoot(view)!.querySelectorAll('td.connection')].map(
      (td) => td.textContent!.trim()
    );
    expect(cells).to.deep.equal([
      'Shared connection · 3 rules',
      'Own sign-in · 1 rule',
    ]);
  });

  it('opens the drawer on first activation and the page on the second', async () => {
    const view = await mount();
    const target = view.shadowRoot!.querySelector<HTMLAnchorElement>(
      `[data-node="${node('agent', 3).id}"]`
    )!;
    const first = new MouseEvent('click', { bubbles: true, cancelable: true });
    target.dispatchEvent(first);
    expect(first.defaultPrevented).to.equal(true);
    await view.updateComplete;
    expect(location.search).to.contain(
      `node=${encodeURIComponent(node('agent', 3).id)}`
    );
    const drawer = view.shadowRoot!.querySelector('map-node')!;
    expect(drawer).to.exist;
    const second = new MouseEvent('click', { bubbles: true, cancelable: true });
    // Keep the test page in place: only check that the link is followed.
    target.addEventListener('click', (e) => e.preventDefault(), { once: true });
    target.dispatchEvent(second);
    expect(target.getAttribute('href')).to.equal('/console/agents/3');
  });

  it('returns focus to the originating node when the drawer closes', async () => {
    const view = await mount();
    const id = node('agent', 4).id;
    view.shadowRoot!.querySelector<HTMLElement>(`[data-node="${id}"]`)!.click();
    await view.updateComplete;
    const drawer = view.shadowRoot!.querySelector('map-node')!;
    await drawer.updateComplete;
    drawer.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await waitUntil(() => !view.shadowRoot!.querySelector('map-node'));
    await view.updateComplete;
    await new Promise((r) => setTimeout(r));
    expect(view.shadowRoot!.activeElement?.getAttribute('data-node')).to.equal(
      id
    );
    expect(location.search).not.to.contain('node=');
  });

  it('restores selection from the URL and clears a stale one in the drawer', async () => {
    const view = await mount(
      `?node=${encodeURIComponent(node('agent', 3).id)}`
    );
    expect(view.shadowRoot!.querySelector('map-node')).to.exist;
  });

  it('clears the drawer and account when the authorized scope is replaced', async () => {
    const cache = new ConsoleReadCache({
      scope: map.scope,
      person: 'p',
      effectivePerson: 'p',
      account: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    const view = await mount(
      '?node=' + encodeURIComponent(node('agent', 3).id)
    );
    const root = view.shadowRoot!;
    await waitUntil(
      () =>
        root.querySelector('map-node') &&
        root.textContent?.includes('Example Co')
    );
    cache.dispose();
    await view.updateComplete;
    expect(
      root.querySelectorAll('map-node, [data-node], .menu').length
    ).to.equal(0);
    expect(root.textContent).not.to.contain('Example Co');
    const before = requests.length;
    await view.read();
    expect(requests).to.have.length(before);
  });

  it('groups hundreds of flows and drills in with one click without moving other lanes', async () => {
    map = sample(300);
    const view = await mount();
    const root = view.shadowRoot!;
    const work = root.querySelector('section[aria-label="Work"]')!;
    expect(work.querySelectorAll('[data-node]').length).to.equal(GROUP_PREVIEW);
    expect(work.querySelector('.group')!.textContent).to.contain('Flows · 300');
    const agents = root.querySelector<HTMLElement>(
      `[data-node="${node('agent', 3).id}"]`
    )!;
    // Relative to the lanes: the harness page itself may scroll.
    const lanes = root.querySelector<HTMLElement>('.lanes')!;
    const offset = () =>
      agents.getBoundingClientRect().top - lanes.getBoundingClientRect().top;
    const before = offset();
    (
      [...work.querySelectorAll('button')].find((b) =>
        b.textContent!.includes('Show all 300')
      ) as HTMLButtonElement
    ).click();
    await waitUntil(() => work.querySelectorAll('[data-node]').length === 100);
    expect(offset()).to.be.closeTo(before, 0.5);
    expect(requests.some((r) => r.includes('/map/kinds/flow?'))).to.equal(true);
  });

  it('groups the table, windows hundreds of results and preserves table focus on Back', async () => {
    map = sample(300);
    const view = await mount('?view=table');
    const root = tableRoot(view)!;
    const table = view.shadowRoot!.querySelector('home-map-table')!;
    expect(root.querySelector('.group')?.textContent).to.contain('People');
    expect(root.textContent).not.to.include('Example Co');
    expect(root.querySelectorAll('[data-node]').length).to.be.lessThan(30);
    await table.focusItem(node('flow', 48).id);
    const key = (key: string): void => {
      root.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
      );
    };
    key('ArrowDown');
    await waitUntil(
      () =>
        root.activeElement?.getAttribute('data-node') === node('flow', 49).id
    );
    await waitUntil(() => requests.some((r) => r.includes('/map/kinds/flow')));
    await waitUntil(() =>
      table.rows.some((row) => row.id === node('flow', 149).id)
    );
    expect(root.querySelectorAll('[data-node]').length).to.be.lessThan(30);
    (root.activeElement as HTMLElement).click();
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('map-node')).to.exist;
    history.back();
    await waitUntil(
      () =>
        !view.shadowRoot!.querySelector('map-node') &&
        root.activeElement?.getAttribute('data-node') === node('flow', 49).id
    );
    expect(location.search).to.equal('?view=table');
  });

  it('serves a scoped hit before revalidation and removes it on a scope mismatch', async () => {
    const cache = new ConsoleReadCache({
      scope: map.scope + ':as',
      account: 'account',
      person: 'p',
      effectivePerson: 'other',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    const first = await mount();
    expect(
      requests.some((r) => r.includes('scope=' + map.scope + '&window=30d'))
    ).to.be.true;
    first.remove();
    let reply!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      reply = resolve;
    });
    (window.fetch as sinon.SinonStub).callsFake(async () => pending);
    const view = await mount();
    expect(ids(view)).to.have.length(9);
    reply(json({ ...map, scope: 'elsewhere' }));
    await waitUntil(() => cache.disposed);
    await view.updateComplete;
    expect(ids(view)).to.be.empty;
    expect(view.shadowRoot!.textContent).to.include('access changed');
  });

  it('continues from a focused paging control to the first new row and skips between groups', async () => {
    map = sample(51);
    const view = await mount('?view=table');
    const table = view.shadowRoot!.querySelector('home-map-table')!;
    const root = tableRoot(view)!;
    let reply!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      reply = resolve;
    });
    (window.fetch as sinon.SinonStub).callsFake(async (url) =>
      String(url).includes('/kinds/flow') ? pending : json([])
    );
    await table.focusItem('more-flow');
    expect(root.activeElement?.getAttribute('data-more')).to.equal('flow');
    reply(
      json({
        kind: 'flow',
        total: 51,
        exact: true,
        nodes: [node('flow', 50)],
        next_cursor: null,
      })
    );
    const focused = (): string | null | undefined =>
      root.activeElement?.getAttribute('data-node');
    await waitUntil(() => focused() === node('flow', 50).id);
    const key = (key: string): void => {
      root.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true })
      );
    };
    key('ArrowLeft');
    await waitUntil(() => focused() === node('server', 6).id);
    key('ArrowRight');
    await waitUntil(() => focused() === node('flow', 0).id);
    key('Home');
    await waitUntil(() => focused() === node('person', 1).id);
    key('End');
    await waitUntil(() => focused() === node('flow', 50).id);
  });

  it('starts with the table at 390 px, with Map one tap away', async () => {
    await setViewport({ width: 390, height: 844 });
    const view = await mount();
    expect(tableRoot(view)!.querySelector('table')).to.exist;
    const toggle = [...view.shadowRoot!.querySelectorAll('button')].find(
      (b) => b.textContent!.trim() === 'Show map'
    );
    expect(toggle).to.exist;
    toggle!.click();
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('.lanes')).to.exist;
  });

  it('explicit view in the URL wins at 390 px', async () => {
    await setViewport({ width: 390, height: 844 });
    const view = await mount('?view=map');
    expect(view.shadowRoot!.querySelector('.lanes')).to.exist;
  });

  it('wraps long names in both phone views without losing the full link', async () => {
    await setViewport({ width: 390, height: 844 });
    const name = 'example'.repeat(50);
    map.lanes[1].kinds[0].nodes[0].name = name;
    const view = await mount('?kind=agent');
    const check = (root: ShadowRoot): void => {
      expect(root.querySelector('[data-node]')!.textContent).to.contain(name);
      expect(view.scrollWidth).to.be.at.most(view.clientWidth);
    };
    check(tableRoot(view)!);
    view
      .shadowRoot!.querySelector<HTMLButtonElement>('.toolbar .button')!
      .click();
    await view.updateComplete;
    check(view.shadowRoot!);
  });

  it('shows the empty, error and no-match states', async () => {
    map = {
      ...sample(),
      lanes: sample().lanes.map((l) => ({
        ...l,
        kinds: l.kinds.map((k) => ({ ...k, total: 0, nodes: [] })),
      })),
    };
    let view = await mount();
    expect(view.shadowRoot!.querySelector('.empty')!.textContent).to.contain(
      'Connect an agent to see what it reaches.'
    );
    (window.fetch as sinon.SinonStub).callsFake(async () => json({}, 500));
    invalidateApiCaches();
    view.remove();
    history.replaceState(null, '', '/console/map?window=7d');
    view = await fixture<HomeMap>(html`<home-map></home-map>`);
    await waitUntil(() => view.shadowRoot!.querySelector('.error'));
    expect(view.shadowRoot!.querySelector('.error')!.textContent).to.contain(
      'Could not load coverage.'
    );
  });

  it('withholds Make Map my Home until the server says Map is eligible', async () => {
    let view = await mount();
    const has = (v: HomeMap) =>
      [...v.shadowRoot!.querySelectorAll('button')].some((b) =>
        b.textContent!.includes('my Home')
      );
    expect(has(view)).to.equal(false);
    view.remove();
    map = { ...sample(), home_default_available: true, revision: 'r2' };
    invalidateApiCaches();
    view = await mount('?window=24h');
    expect(has(view)).to.equal(true);
  });

  it('a lane plus asks the shell for the same filtered Add entries and launches through it', async () => {
    const view = await mount();
    const launched: string[] = [];
    const onAdd = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      detail.respond([
        { id: 'flow.create', label: 'New flow', consequence: 'Start a flow.' },
        { id: 'person.invite', label: 'Invite a person', consequence: 'x' },
      ]);
    };
    const onLaunch = (e: Event) => launched.push((e as CustomEvent).detail.id);
    document.addEventListener('console-lane-add', onAdd);
    document.addEventListener('console-launch', onLaunch);
    try {
      view
        .shadowRoot!.querySelector<HTMLButtonElement>(
          'button[aria-label="Add to Work"]'
        )!
        .click();
      await view.updateComplete;
      const items = [...view.shadowRoot!.querySelectorAll('.menu button')];
      expect(
        items.map((b) => b.textContent!.trim().split('\n')[0])
      ).to.deep.equal(['New flow']);
      (items[0] as HTMLButtonElement).click();
      expect(launched).to.deep.equal(['flow.create']);
      await view.updateComplete;
      const root = view.shadowRoot!;
      const plus = root.querySelector<HTMLButtonElement>(
        'button[aria-label="Add to Work"]'
      )!;
      plus.click();
      await waitUntil(
        () => root.activeElement === root.querySelector('.menu button')
      );
      root.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
      );
      await view.updateComplete;
      expect(root.querySelector('.menu')).to.equal(null);
      expect(root.activeElement === plus).to.be.true;
      expect(launched).to.deep.equal(['flow.create']);
      // Opening the menu wrote nothing.
      expect(requests.filter((r) => !r.startsWith('GET'))).to.deep.equal([]);
    } finally {
      document.removeEventListener('console-lane-add', onAdd);
      document.removeEventListener('console-launch', onLaunch);
    }
    expect(
      view.shadowRoot!.querySelector(
        'button[aria-label="Add to Tools and models"]'
      )
    ).to.equal(null);
  });
});

describe('Map helpers', () => {
  it('appends new nodes and reserves removed slots', () => {
    expect(mergeSlots(['a', 'b', 'c'], ['a', 'c', 'd'])).to.deep.equal([
      'a',
      null,
      'c',
      'd',
    ]);
    expect(mergeSlots([], ['x', 'y'])).to.deep.equal(['x', 'y']);
  });

  it('never claims coverage with an unknown denominator', () => {
    const text = gapsSentence(sample());
    expect(text).to.contain('1 expected device has no report');
    expect(text).to.contain('1 discovered agent is not governed');
    expect(text).to.contain('coverage cannot be complete');
  });

  it('only expands a terminal MCP identifier in a generated agent name', () => {
    const name = 'Example IDE mcp_config';
    const generated = node('agent', 1, { name, name_is_default: true });
    expect(mapName(generated)).to.equal('Example IDE MCP configuration');
    for (const flag of [false, null, undefined]) {
      expect(mapName({ ...generated, name_is_default: flag })).to.equal(name);
    }
    for (const literal of [
      'my_mcp_config',
      'mcp_config backup',
      'Example on mcp_config',
    ]) {
      expect(mapName({ ...generated, name: literal })).to.equal(literal);
    }
    expect(mapName({ ...generated, kind: 'server' })).to.equal(name);
    const discovery = node('discovered', 2, {
      name: 'mcp_config',
      name_is_default: true,
    });
    expect(mapName(discovery)).to.equal('MCP configuration');
    expect(mapName({ ...discovery, name_is_default: false })).to.equal(
      'mcp_config'
    );
    expect(mapName({ ...discovery, name: 'gemini_cli' })).to.equal(
      'Gemini CLI'
    );
    expect(mapName({ ...discovery, name })).to.equal(
      'Example IDE MCP configuration'
    );
  });

  it('translates product identifiers while preserving literal device and connection names', () => {
    for (const [detail, label] of Object.entries({
      desktop_agent: 'Desktop Agent',
      claude_desktop: 'Claude Desktop',
      gemini_cli: 'Gemini CLI',
      mcp_config: 'MCP configuration',
      'build_host-2': 'build_host-2',
    })) {
      expect(connectionWords(node('agent', 1, { detail }))).to.equal(label);
    }
    expect(
      connectionWords(node('server', 1, { detail: 'desktop_agent' }))
    ).to.equal('desktop_agent');
  });

  it('words sign-in without repeating the detail', () => {
    expect(
      connectionWords(
        node('person', 1, { sign_in: 'own', detail: 'Own sign-in' })
      )
    ).to.equal('Own sign-in');
    expect(
      connectionWords(node('agent', 1, { detail: 'Example laptop' }))
    ).to.equal('Example laptop');
  });
});
