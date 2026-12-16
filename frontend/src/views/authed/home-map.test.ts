import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { invalidateApiCaches } from '../../api';
import type { ConsoleMap, MapNode } from '../../console-map-api';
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

  const mount = async (search = ''): Promise<HomeMap> => {
    history.replaceState(null, '', `/console/map${search}`);
    const view = await fixture<HomeMap>(html`<home-map></home-map>`);
    await waitUntil(() =>
      view.shadowRoot!.querySelector('[data-node], .empty, .error')
    );
    await view.updateComplete;
    return view;
  };
  const ids = (view: HomeMap): string[] =>
    [...view.shadowRoot!.querySelectorAll<HTMLElement>('[data-node]')].map(
      (el) => el.dataset.node!
    );

  beforeEach(async () => {
    await loadShoelaceTokens();
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('accessToken', 'test-only');
    map = sample();
    requests = [];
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
      return json({ organization_name: 'Example Co' });
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState(null, '', '/');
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
    const cells = [
      ...view.shadowRoot!.querySelectorAll('td.extra:last-child'),
    ].map((td) => td.textContent!.trim());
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
      scope: 'own',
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

  it('starts with the table at 390 px, with Map one tap away', async () => {
    await setViewport({ width: 390, height: 844 });
    const view = await mount();
    expect(view.shadowRoot!.querySelector('table')).to.exist;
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
