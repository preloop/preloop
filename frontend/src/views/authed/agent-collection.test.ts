import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import { setViewport, sendKeys } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { setConsoleSession } from '../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { Router } from '../../router';
import { pageTitle } from '../../utils/page-title';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import type { ConsoleSession } from '../../console-session';
import {
  CI_ACTIONS,
  ciAdministration as ci,
} from '../../ci-administration-api';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
  type RecordedCall,
} from '../../test-helpers/capability-api';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';
import './agent-inventory';
import './connections-view';
import './settings/ci-directory';

const agents = '/api/v1/agents/directory',
  connections = '/api/v1/agents/connections',
  summary = '/api/v1/agents/discovery-summary';
const base = '/api/v1/ci-identities';
const page = (
  path: string,
  items: unknown[],
  matched = items.length
): MockRoute => ({
  path,
  body: ({ search }: RecordedCall) =>
    search.includes('count=true')
      ? {
          total: matched,
          matched,
          managed: Math.max(matched - 2, 0),
          kinds: ['custom'],
          sources: ['cli'],
          groups: { custom: matched },
          usage_sort: ['requests', 'tokens', 'spend', 'unsubscribed'],
        }
      : { items, nextCursor: null },
});
const button = (root: ParentNode, label: string): HTMLElement =>
  [...root.querySelectorAll<HTMLElement>('sl-button')].find(
    (e) => e.textContent?.trim() === label
  )!;
const list = (root: ShadowRoot): ShadowRoot =>
  root.querySelector('tool-directory-list')!.shadowRoot!;
const rows = Array.from({ length: 40 }, (_, i) => ({
  id: String(i),
  name: 'Worker ' + i,
  agent_kind: 'custom',
  source: 'cli',
  state: 'active',
  agent: { activity_status: 'idle' },
  manageable: true,
  connections: [],
}));
// The profile must match the directory session. The frame can independently
// narrow this grant, even when the response still includes prices.
const spendProfile = {
  id: 'self',
  account_id: 'account',
  permissions: ['view_agents', 'view_cost'],
};
const app = {
  id: 'app:self:editor',
  name: 'Editor',
  own: true,
  subject: 'Me',
  user_id: 'self',
  client_id: 'editor',
  kind: 'app',
  state: 'active',
  inherited: [],
};
const binding = {
  version: 1,
  project_id: 'project',
  flow_id: 'flow',
  actions: ['flow:trigger'],
};
const caps = {
  available: true,
  can_view: true,
  can_manage: true,
  supported_actions: [...CI_ACTIONS],
};
const identity = {
  id: 'ci',
  name: 'Build',
  repository_slug: 'example/api',
  is_active: true,
  grant: binding,
  keys: [
    {
      id: 'expired',
      actions: binding.actions,
      is_active: true,
      expires_at: '2000-01-01T00:00:00Z',
    },
  ],
  state: 'expired',
  subscriptions: [],
};
const ciRoutes = (manage = true): MockRoute[] => [
  { path: base + '/capabilities', body: { ...caps, can_manage: manage } },
  page(base + '/directory', [identity]),
  {
    path: base + '/preview',
    method: 'POST',
    body: ({ body }: RecordedCall) => ({
      ...(body as object),
      repository_slug: 'example/api',
      runner_pool: 'server',
    }),
  },
  {
    path: '/api/v1/projects',
    body: [
      { id: 'project', name: 'API' },
      { id: 'other', name: 'Other' },
    ],
  },
  {
    path: '/api/v1/flows/lookup',
    body: [{ id: 'flow', name: 'Review', ci_project_ids: ['project'] }],
  },
];

describe('Agents and connections directories', () => {
  let session: ConsoleSession, api: MockApi, original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    session = {
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
  });
  afterEach(() => {
    history.replaceState(history.state, '', original);
    session.cache.dispose();
    api.restore();
    sinon.restore();
    localStorage.clear();
    sessionStorage.clear();
  });
  async function inventory(): Promise<ShadowRoot> {
    const el = await fixture(
      html`<agent-inventory
        .session=${session}
        .actions=${() => []}
      ></agent-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.name a'));
    return root;
  }
  it('shows signed-in apps first with server totals and an explicit all states choice', async () => {
    const states = {
      active: 9,
      expired: 1,
      inactive: 2,
      revoked: 152,
      paused: 2,
      retired: 1,
      no_key: 3,
    };
    api = mockApi({
      routes: [
        {
          path: connections,
          body: ({ search }: RecordedCall) => {
            const q = new URLSearchParams(search);
            return q.has('count')
              ? {
                  total: 170,
                  matched: q.get('state') === 'active' ? 9 : 170,
                  states,
                  ci: true,
                }
              : { items: [app], nextCursor: null };
          },
        },
      ],
    });
    const el = await fixture(
      html`<connections-view .session=${session}></connections-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.name a'));
    expect(list(root).textContent).to.contain('Signed in');
    expect(
      api
        .callsTo(connections)
        .map((c) => new URLSearchParams(c.search).get('state'))
    ).to.eql(['active', 'active']);
    const count = root.querySelector('.count')!.textContent!;
    for (const text of [
      '9 active',
      '1 expired',
      '2 inactive',
      '152 revoked',
      '2 paused',
      '1 retired',
      '3 no key',
    ])
      expect(count).to.contain(text);
    const select = root.querySelector(
      'sl-select[aria-label="Connection state"]'
    )!;
    expect(select.textContent).to.contain('All states');
    expect(select.textContent).to.contain('Inactive');
    Object.assign(select, { value: 'all' });
    select.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => api.callsTo(connections).length === 4);
    expect(
      api
        .callsTo(connections)
        .slice(-2)
        .every((c) => c.search.includes('state=all'))
    ).to.equal(true);
    expect(location.search).to.contain('state=all');
    await waitUntil(() =>
      root
        .querySelector('.count')
        ?.getAttribute('title')
        ?.includes('170 of 170 connections')
    );
  });
  it('drops a delayed history page after the count loses access', async () => {
    api = mockApi();
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    api.stub
      .withArgs(sinon.match(/agents\/connections\?/))
      .callsFake((input: string) =>
        input.includes('count=true')
          ? Promise.resolve(Response.json({}, { status: 403 }))
          : pending
      );
    const el = await fixture(
      html`<connections-view
        .session=${session}
        address="/console/agents/connections?state=all"
      ></connections-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('Access changed'));
    finish(Response.json({ items: [app], nextCursor: null }));
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => resolve())
    );
    expect(root.querySelector('tool-directory-list')).to.equal(null);
    expect(root.querySelector('sl-select')).to.equal(null);
    expect(root.querySelector('connect-agent')).to.equal(null);
  });
  it('opens historical bookmarks and offers history when every key is revoked', async () => {
    api = mockApi({
      routes: [
        {
          path: connections,
          body: ({ search }: RecordedCall) => {
            const q = new URLSearchParams(search);
            const active = q.get('state') === 'active';
            return q.has('count')
              ? { total: 1, matched: active ? 0 : 1, states: { revoked: 1 } }
              : {
                  items: active ? [] : [{ ...app, state: 'revoked' }],
                  nextCursor: null,
                };
          },
        },
      ],
    });
    const el = await fixture(
      html`<connections-view .session=${session}></connections-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!button(root, 'Show all states'));
    expect(root.textContent).not.to.contain('Connect an app');
    button(root, 'Show all states').click();
    await waitUntil(() =>
      root
        .querySelector('tool-directory-list')
        ?.shadowRoot?.textContent?.includes('Revoked')
    );
    Object.assign(el, {
      address: '/console/agents/connections?identify=app:self:editor',
    });
    await waitUntil(() => api.callsTo(connections).length === 6);
    expect(
      api
        .callsTo(connections)
        .slice(-2)
        .every((c) => c.search.includes('state=all'))
    ).to.equal(true);
    await waitUntil(() => !!list(root).querySelector('.action button'));
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!list(root).querySelector('.details'));
    expect(button(list(root), 'Revoke connection')).to.equal(undefined);
  });
  it('keeps shared and withheld usage separate from priced directory rows', async () => {
    session.permissions = ['view_agents', 'view_cost'];
    const summaries = [
      { is_shared: true, read_only: true },
      { cost_withheld: true, estimated_cost: 1.25 },
      { estimated_cost: null, cost_unpriced_requests: 1 },
      { estimated_cost: 0.25, cost_unpriced_requests: 1 },
      { estimated_cost: 0, cost_unpriced_requests: 0 },
      { estimated_cost: 0.5, cost_unpriced_requests: null },
      { usage_computed: false, estimated_cost: 0 },
    ];
    const items = summaries.map((agent, i) => ({
      ...rows[i],
      agent: i === 0 ? agent : { ...rows[i].agent, ...agent },
      manageable: false,
      state: i === 0 ? 'shared' : 'active',
    }));
    api = mockApi({ routes: [page(agents, items)] });
    const table = list(await inventory());
    const cells = table.querySelectorAll('td.fact:nth-child(8)');
    expect(cells[0].textContent).not.to.contain('$');
    expect(cells[1].textContent).not.to.contain('$');
    expect(cells[2].textContent).to.contain('Unpriced');
    expect(cells[3].textContent).to.contain('≥ $0.25');
    expect(cells[4].textContent).to.contain('$0.00');
    expect(cells[5].querySelector('[title]')?.getAttribute('title')).to.contain(
      'coverage not checked'
    );
    expect(cells[6].textContent).not.to.contain('$');
    table.querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!table.querySelector('.details'));
    expect(table.querySelector('.details')!.textContent).not.to.match(
      /0 requests|0 tokens/
    );
  });
  it('ignores a supplied directory amount without view_cost', async () => {
    session.permissions = ['view_agents'];
    const item = {
      ...rows[0],
      agent: { ...rows[0].agent, estimated_cost: 1.25 },
    };
    api = mockApi({ routes: [page(agents, [item])] });
    const table = list(await inventory());
    expect(table.querySelector('tbody')!.innerHTML).not.to.contain('1.25');
    expect(table.textContent).not.to.contain('Spend');
  });
  const used = {
    ...rows[0],
    connection_counts: { active: 1 },
    connections: [{ name: 'agent-key-0a1b', id: 'k', state: 'active' }],
    agent: {
      activity_status: 'idle',
      model_gateway_configured: true,
      mcp_proxy_configured: true,
      total_requests: 1200,
      token_usage: { total_tokens: 45000 },
      estimated_cost: 2,
      cost_unpriced_requests: 0,
      subscription_usage_computed: true,
      subscription_usage: {
        request_count: 4,
        covered_requests: 4,
        api_equivalent_cost: 3,
      },
    },
  };
  const header = (root: ShadowRoot, label: string): HTMLButtonElement =>
    [...list(root).querySelectorAll<HTMLButtonElement>('th button')].find(
      (b) => b.textContent!.trim() === label
    )!;
  it('shows and sorts usage in the list, with a readable connection', async () => {
    api = mockApi({
      routes: [page(agents, [used]), { path: summary, body: {} }],
    });
    const root = await inventory();
    const row = list(root).querySelector('tr.data')!;
    expect(row.textContent).to.contain('Models and tools');
    expect(row.textContent).not.to.contain('agent-key-0a1b');
    expect(row.textContent).to.contain('1.2K');
    expect(row.textContent).to.contain('45K');
    expect(row.textContent).to.contain('$2.00');
    await waitUntil(() => !!header(root, 'Tokens'));
    header(root, 'Tokens').click();
    await waitUntil(() =>
      api.callsTo(agents).some((c) => c.search.includes('sort=-tokens'))
    );
    header(root, 'Tokens').click();
    await waitUntil(() =>
      api.callsTo(agents).some((c) => c.search.includes('sort=tokens'))
    );
  });
  it('remembers the chosen columns and can reset them', async () => {
    api = mockApi({
      routes: [page(agents, [used]), { path: summary, body: {} }],
    });
    let root = await inventory();
    const toggle = (id: string, visible: boolean): boolean =>
      root
        .querySelector('column-picker')!
        .dispatchEvent(
          new CustomEvent('column-toggle', { detail: { id, visible } })
        );
    expect(list(root).textContent).not.to.contain('Without subscriptions');
    toggle('unsubscribed', true);
    toggle('owner', false);
    await waitUntil(() =>
      list(root).textContent!.includes('Without subscriptions')
    );
    expect(list(root).textContent).to.contain('$5.00');
    expect(list(root).textContent).not.to.contain('Owner');
    root = await inventory();
    expect(list(root).textContent).to.contain('Without subscriptions');
    root
      .querySelector('column-picker')!
      .dispatchEvent(new CustomEvent('columns-reset'));
    await waitUntil(() => list(root).textContent!.includes('Owner'));
  });
  it('offers no amount and no order by amount without view_cost', async () => {
    session.permissions = ['view_agents'];
    history.replaceState({}, '', '/console/agents?sort=-spend');
    api = mockApi({
      routes: [page(agents, [used]), { path: summary, body: {} }],
    });
    const root = await inventory();
    expect(
      api.callsTo(agents).some((c) => c.search.includes('spend'))
    ).to.equal(false);
    const offered = root.querySelector('column-picker')!.columns;
    expect(offered.map((c) => c.id)).not.to.include.members(['spend']);
    expect(offered.map((c) => c.id)).to.include.members(['requests', 'tokens']);
  });
  it('returns to last seen when usage cannot be ordered yet', async () => {
    history.replaceState({}, '', '/console/agents?sort=-tokens');
    api = mockApi({
      routes: [
        {
          path: agents,
          body: ({ search }: RecordedCall) =>
            search.includes('count=true')
              ? { total: 1, matched: 1, kinds: [], sources: [], usage_sort: [] }
              : { items: [used], nextCursor: null },
        },
        { path: summary, body: {} },
      ],
    });
    const root = await inventory();
    await waitUntil(() =>
      root.textContent!.includes('Agents are shown by last seen.')
    );
    expect(Boolean(header(root, 'Tokens'))).to.equal(false);
    expect(location.search).not.to.contain('sort');
  });
  it('bounds agent previews and links to the complete history for this agent', async () => {
    api = mockApi({
      routes: [
        page(agents, [
          {
            ...rows[0],
            connection_counts: { active: 3, expired: 1, revoked: 93 },
            connections: [
              { name: 'Previous', id: 'old', state: 'revoked' },
              { name: 'Current', id: 'live', state: 'active' },
            ],
          },
        ]),
        { path: summary, body: {} },
      ],
    });
    const root = await inventory();
    expect(list(root).textContent).to.contain('Key only · 3 keys');
    expect(
      list(root).querySelector('.fact [title="Current"]'),
      'the key name is one hover away'
    ).to.exist;
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!list(root).querySelector('.details'));
    const details = list(root).querySelector('.details')!;
    expect(details.textContent).not.to.contain('Previous');
    expect(details.textContent).to.include('93 revoked');
    expect(
      details.querySelector('a[href$="?agent=0&state=all"]')?.textContent
    ).to.include('97');
    expect(details.querySelector('a[href$="identify=key:live"]')).to.exist;
    expect(api.callsTo(connections)).to.have.length(0);
  });
  it('opens a discovered agent in place from its name', async () => {
    api = mockApi({
      routes: [
        page(agents, [
          {
            ...rows[0],
            agent: null,
            state: 'discovered',
            candidate_id: 'candidate',
          },
        ]),
      ],
    });
    const root = await inventory();
    const address = location.href;
    const name = list(root).querySelector<HTMLAnchorElement>('td.name a')!;
    name.click();
    await waitUntil(() => !!list(root).querySelector('.details'));
    expect(list(root).querySelector('.details')!.textContent).to.include(
      'Reported by'
    );
    expect(location.href).to.equal(address);
  });
  it('retains the reversible discovery action without a type decision', async () => {
    session.permissions = ['view_agents', 'manage_own_agents'];
    api = mockApi({
      routes: [
        page(agents, [
          {
            ...rows[0],
            agent: null,
            state: 'discovered',
            candidate_id: 'candidate',
          },
        ]),
      ],
    });
    const root = await inventory();
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!button(list(root), 'Ignore discovery'));
    button(list(root), 'Ignore discovery').click();
    expect(await answerConfirmDialog(false)).to.include('restore');
    expect(api.calls.every((c) => c.method === 'GET')).to.equal(true);
  });
  it('requires both the installation and account capability for seats, preserving load errors', async () => {
    const seat = '/api/v1/cost/copilot/seat-activity';
    let enabled = false;
    api = mockApi({
      routes: [
        {
          path: agents,
          body: ({ search }: RecordedCall) =>
            search.includes('count=true')
              ? { total: 1, matched: 1, copilot_seat_activity: enabled }
              : { items: [rows[0]], nextCursor: null },
        },
        { path: summary, body: {} },
        { path: seat, status: 500 },
      ],
    });
    const root = await inventory();
    const host = root.host as HTMLElement & {
      refresh: () => void;
      features: Record<string, boolean>;
    };
    host.features = { copilot_seat_activity: true };
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(api.callsTo(seat)).to.have.length(0);
    enabled = true;
    host.refresh();
    await waitUntil(
      () =>
        !!root
          .querySelector('copilot-activity-panel')
          ?.shadowRoot?.querySelector('[role=alert]')
    );
    expect(api.callsTo(seat)).to.have.length(1);
    session.cache.dispose();
    await waitUntil(() => !root.querySelector('copilot-activity-panel'));
  });
  it('reads the whole device and owner of an agent in the table', async () => {
    api = mockApi({
      profile: spendProfile,
      routes: [
        page(
          agents,
          rows.map((row, i) => ({
            ...row,
            owner: 'Jane Doe-Example of Engineering',
            device: `MacBook-Pro-of-Jane-Doe-in-the-example-office-${i}`,
          }))
        ),
        { path: summary, body: { types: [], definitions: 3 } },
      ],
    });
    await loadShoelaceTokens();
    await setViewport({ width: 1200, height: 844 });
    try {
      const root = await inventory();
      await waitUntil(() => list(root).querySelector('.data small'));
      const cell = [
        ...list(root).querySelectorAll('.data td.fact:has(> small)'),
      ].find((f) => f.textContent!.includes('MacBook'))!;
      for (const part of [cell, ...cell.querySelectorAll('span, small')])
        expect(part.scrollWidth, part.className).to.be.at.most(
          Math.max(part.clientWidth, cell.clientWidth) + 1
        );
      expect(
        getComputedStyle(cell.querySelector('small')!).whiteSpace
      ).to.equal('normal');
    } finally {
      await setViewport({ width: 800, height: 600 });
    }
  });
  it('says on a phone when an agent was seen and what it cost, and gives the list the screen', async () => {
    const now = new Date(Date.now() - 5 * 60000).toISOString();
    api = mockApi({
      profile: spendProfile,
      routes: [
        page(
          agents,
          rows.map((row) => ({
            ...row,
            seen: now,
            agent: {
              activity_status: 'idle',
              estimated_cost: 12.3,
              cost_unpriced_requests: 0,
              total_requests: 4,
            },
          }))
        ),
        { path: summary, body: { types: [], definitions: 3 } },
      ],
    });
    await loadShoelaceTokens();
    await setViewport({ width: 390, height: 844 });
    try {
      const root = await inventory();
      await waitUntil(() => root.querySelector('.notice:not(.placeholder)'));
      const line = list(root).querySelector('.data [data-recency]')!;
      expect(line.checkVisibility()).to.equal(true);
      expect(line.textContent!.replace(/\s+/g, ' ')).to.match(
        /Seen 5 ?m.* · \$12\.30/
      );
      const notice = root.querySelector<HTMLElement>('.notice')!;
      const scroller = list(root).querySelector('tbody')!;
      expect(notice.checkVisibility()).to.equal(true);
      scroller.scrollTop = 200;
      await waitUntil(() => !notice.checkVisibility());
      expect(scroller.scrollTop).to.be.greaterThan(0);
      scroller.scrollTop = 0;
      await waitUntil(() => notice.checkVisibility());
    } finally {
      await setViewport({ width: 1280, height: 800 });
    }
  });
  it('keeps headings on one line and places phone sort and state inside Filters', async () => {
    api = mockApi({
      routes: [page(agents, rows), { path: summary, body: {} }],
    });
    await loadShoelaceTokens();
    try {
      const root = await inventory();
      for (const width of [1440, 1280]) {
        await setViewport({ width, height: 900 });
        const listHost = root.querySelector<HTMLElement>(
          'tool-directory-list'
        )!;
        listHost.style.width = width - 296 + 'px';
        expect(
          list(root).querySelector('thead tr')!.getBoundingClientRect().height
        ).to.be.at.most(44);
        listHost.style.width = '';
      }
      await setViewport({ width: 390, height: 844 });
      const state = root.querySelector<HTMLElement>(
        '[aria-label="All states"]'
      )!;
      expect(state.getClientRects().length).to.equal(0);
      expect(
        list(root).querySelector('.sort')!.getClientRects().length
      ).to.equal(0);
      // The card says whose agent it is and where it runs.
      const whose = list(root).querySelector('.data .compact-summary')!;
      expect(whose.checkVisibility()).to.equal(true);
      expect(whose.textContent!.replace(/\s+/g, ' ').trim()).to.match(
        /^Unassigned · Unknown device ?Seen /
      );
      button(root, 'Filters').click();
      await waitUntil(() => !!root.querySelector('[aria-label="Sort by"]'));
      expect(state.getBoundingClientRect().height).to.be.at.least(44);
      const sort = root.querySelector('[aria-label="Sort by"]')!;
      Object.assign(sort, { value: 'name' });
      sort.dispatchEvent(new Event('sl-change'));
      await waitUntil(
        () =>
          api.callsTo(agents).filter((c) => c.search.includes('sort=name'))
            .length === 2
      );
    } finally {
      await setViewport({ width: 1280, height: 800 });
    }
  });
  it('focuses Add an agent and returns Escape to its modern trigger', async () => {
    api = mockApi({
      routes: [page(agents, rows), { path: summary, body: {} }],
    });
    await import('./agents-view');
    history.replaceState({}, '', '/console/agents');
    setNewConsoleForTest(true);
    setConsoleSession(session);
    try {
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => !!root.querySelector('agent-inventory'));
      const inventory = root.querySelector('agent-inventory')!.shadowRoot!;
      const trigger = button(inventory, 'Add an agent');
      trigger.focus();
      await sendKeys({ press: 'Enter' });
      // The production setup owns its dialog.
      const dialog = () =>
        root
          .querySelector('add-agent')
          ?.shadowRoot?.querySelector('sl-dialog[open][label="Add an agent"]');
      await waitUntil(() => !!dialog()?.matches(':focus-within'));
      await sendKeys({ press: 'Escape' });
      await waitUntil(() => !dialog() && trigger.matches(':focus-within'));
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('opens Usage and cost, Cards and Canvas inside the Agents frame', async () => {
    const managed = {
      id: 'agent-1',
      display_name: 'Build agent',
      agent_kind: 'claude_code',
      lifecycle_state: 'active',
      activity_status: 'active_now',
      last_seen_at: '2026-09-06T10:00:00Z',
      total_requests: 3,
      estimated_cost: 0.42,
    };
    api = mockApi({
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        {
          path: '/api/v1/agents',
          body: { items: [managed], total: 1, limit: 50, offset: 0 },
        },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    const permitted = (permissions: string[]) =>
      setConsoleSession({ ...session, permissions });
    try {
      for (const mode of ['metrics', 'cards', 'canvas']) {
        permitted(['view_agents', 'manage_own_agents']);
        history.replaceState({}, '', `/console/agents?view=${mode}&q=build`);
        const host = await fixture(html`<agents-view></agents-view>`);
        const root = host.shadowRoot!;
        await waitUntil(() => root.querySelector('.mode-switch'), mode);
        // The new frame: directory header, no classic chrome.
        const header = root.querySelector('view-header')!;
        expect(header.hasAttribute('directory')).to.equal(true);
        expect(root.querySelector('agent-inventory')).to.equal(null);
        expect(root.querySelector('.extensions-entry')).to.equal(null);
        expect(root.querySelector('discovered-agents-panel')).to.equal(null);
        expect(root.textContent).not.to.contain('Back to all agents');
        expect(root.textContent).not.to.contain('Onboard existing agent');
        const current = root.querySelector('[aria-current="page"]')!;
        expect(current.getAttribute('data-mode')).to.equal(mode);
        // The list link keeps the search and drops only the view.
        expect(
          root.querySelector('[data-mode="list"]')!.getAttribute('href')
        ).to.equal('/console/agents?q=build');
        expect(root.querySelector('list-toolbar')).to.not.equal(null);
        expect(
          root.querySelector('sl-button[href="/console/agents?dialog=add"]')
        ).to.not.equal(null);
      }
      // A narrow screen paints cards for the canvas and says so.
      await setViewport({ width: 390, height: 844 });
      history.replaceState({}, '', '/console/agents?view=canvas');
      const narrow = await fixture(html`<agents-view></agents-view>`);
      await waitUntil(() =>
        narrow
          .shadowRoot!.querySelector('view-header')
          ?.getAttribute('description')
          ?.includes('show as cards')
      );
      await setViewport({ width: 1280, height: 900 });
      // Without view_cost the sentence does not promise cost figures.
      permitted(['view_agents']);
      history.replaceState({}, '', '/console/agents?view=metrics');
      const plain = await fixture(html`<agents-view></agents-view>`);
      await waitUntil(() => plain.shadowRoot!.querySelector('.mode-switch'));
      const said = plain
        .shadowRoot!.querySelector('view-header')!
        .getAttribute('description')!;
      expect(said).to.contain(
        'All-time agent requests, flow executions and tokens.'
      );
      expect(said).not.to.contain('cost');
      expect(
        plain.shadowRoot!.querySelector('[data-mode="metrics"]')!.textContent
      ).to.equal('Usage');
      // Leaving the view (List link, Back) restores the new list frame.
      history.replaceState({}, '', '/console/agents');
      (plain as unknown as { onAfterEnter(): void }).onAfterEnter();
      await waitUntil(
        () => !plain.shadowRoot!.querySelector('.mode-switch'),
        'list'
      );
      history.replaceState({}, '', '/console/agents?view=metrics');
      (plain as unknown as { onAfterEnter(): void }).onAfterEnter();
      await waitUntil(
        () => plain.shadowRoot!.querySelector('.mode-switch'),
        'forward'
      );
      // Without manage_own_agents there is no Add an agent.
      permitted(['view_agents']);
      history.replaceState({}, '', '/console/agents?view=cards');
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => root.querySelector('.mode-switch'));
      expect(
        root.querySelector('sl-button[href="/console/agents?dialog=add"]')
      ).to.equal(null);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('keeps Cards or Canvas for the next visit, whichever console chose it', async () => {
    const KEY = 'preloop.agents.view_mode';
    api = mockApi({
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        {
          path: '/api/v1/agents',
          body: { items: [], total: 0, limit: 50, offset: 0 },
        },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    setConsoleSession({ ...session, permissions: ['view_agents'] });
    const visit = async (path: string) => {
      history.replaceState({}, '', path);
      const host = await fixture(html`<agents-view></agents-view>`);
      await waitUntil(() =>
        host.shadowRoot!.querySelector('.mode-switch, agent-inventory')
      );
      return host.shadowRoot!;
    };
    try {
      localStorage.setItem(KEY, 'cards');
      const cards = await visit('/console/agents');
      expect(location.search).to.equal('?view=cards');
      expect(
        cards.querySelector('[aria-current="page"]')!.getAttribute('data-mode')
      ).to.equal('cards');

      // A filtered link shows the list it names, and changes no choice.
      const filtered = await visit('/console/agents?q=build');
      expect(filtered.querySelector('.mode-switch')).to.equal(null);
      expect(localStorage.getItem(KEY)).to.equal('cards');

      // Usage and cost is a look aside. List is a choice.
      const press = (root: ShadowRoot, mode: string) => {
        const link = root.querySelector<HTMLElement>(`[data-mode="${mode}"]`)!;
        link.addEventListener('click', (event) => event.preventDefault());
        link.click();
      };
      const again = await visit('/console/agents');
      press(again, 'metrics');
      expect(localStorage.getItem(KEY)).to.equal('cards');
      press(again, 'canvas');
      expect(localStorage.getItem(KEY)).to.equal('canvas');
      press(again, 'list');
      expect(localStorage.getItem(KEY)).to.equal('list');
      const list = await visit('/console/agents');
      expect(location.search).to.equal('');
      expect(list.querySelector('.mode-switch')).to.equal(null);
    } finally {
      localStorage.removeItem(KEY);
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('never paints withheld or absent spend as a zero in any view', async () => {
    const base = {
      agent_kind: 'claude_code',
      lifecycle_state: 'active',
      activity_status: 'idle',
      last_seen_at: '2026-09-06T10:00:00Z',
      total_requests: 3,
    };
    const rowsFor = (costs: boolean) => [
      {
        ...base,
        id: 'agent-w',
        display_name: 'Withheld agent',
        ...(costs
          ? { estimated_cost: 0.42 }
          : { estimated_cost: null, cost_withheld: true }),
      },
      { ...base, id: 'agent-z', display_name: 'Zero agent', estimated_cost: 0 },
      { ...base, id: 'agent-u', display_name: 'Unknown agent' },
    ];
    let items = rowsFor(false);
    api = mockApi({
      profile: spendProfile,
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        {
          path: '/api/v1/agents',
          body: () => ({ items, total: 3, limit: 50, offset: 0 }),
        },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    const unit = (root: ShadowRoot, name: string): Element => {
      const all = root.querySelectorAll('tbody tr, .agent-card, .agent-node');
      return Array.from(all).find((el) => el.textContent?.includes(name))!;
    };
    const open = async (mode: string): Promise<ShadowRoot> => {
      history.replaceState({}, '', `/console/agents?view=${mode}`);
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => unit(root, 'Unknown agent'), mode);
      return root;
    };
    try {
      // A reader without view_cost: requests and tokens, never a $0.00.
      setConsoleSession({ ...session, permissions: ['view_agents'] });
      for (const mode of ['metrics', 'cards', 'canvas']) {
        const root = await open(mode);
        const withheld = unit(root, 'Withheld agent');
        expect(withheld.textContent, mode).not.to.contain('$');
        expect(withheld.textContent, mode).to.contain('3');
        if (mode === 'metrics')
          expect(
            withheld.querySelector('[data-testid="spend-absent"]')!.textContent
          ).to.contain('Cost not shown to you');
        else
          expect(
            withheld.querySelector(
              '[data-testid="card-spend"], [data-testid="canvas-spend"]'
            ),
            mode
          ).to.equal(null);
        // Without view_cost even a supplied zero is not shown: it is cost.
        expect(unit(root, 'Zero agent').textContent, mode).not.to.contain('$');
        const unknown = unit(root, 'Unknown agent');
        expect(unknown.textContent, mode).not.to.contain('$');
        if (mode === 'metrics')
          expect(unknown.textContent, mode).to.contain('Cost not shown to you');
        if (mode === 'cards')
          expect(
            root.querySelector('view-header')!.getAttribute('description')
          ).not.to.contain('cost');
      }
      // The authorized reader sees the real figure in every view.
      items = rowsFor(true);
      setConsoleSession({
        ...session,
        permissions: ['view_agents', 'view_cost'],
      });
      for (const mode of ['metrics', 'cards', 'canvas']) {
        const root = await open(mode);
        // A saved page may paint first; the refreshed read carries the cost.
        await waitUntil(
          () => unit(root, 'Withheld agent')?.textContent?.includes('$0.42'),
          `${mode} refreshed cost`
        );
        expect(unit(root, 'Zero agent').textContent, mode).to.contain('$0.00');
        expect(unit(root, 'Unknown agent').textContent, mode).not.to.contain(
          '$'
        );
        if (mode === 'metrics')
          expect(unit(root, 'Unknown agent').textContent).to.contain(
            'No spend recorded'
          );
        if (mode === 'cards')
          expect(
            root.querySelector('view-header')!.getAttribute('description')
          ).to.contain('cost');
      }
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('gates supplied amounts on view_cost without the server flag', async () => {
    const base = {
      agent_kind: 'claude_code',
      lifecycle_state: 'active',
      activity_status: 'idle',
      last_seen_at: '2026-09-06T10:00:00Z',
      total_requests: 3,
    };
    // An older server, a cached page or a late reply: amounts, no flag.
    const items = [
      {
        ...base,
        id: 'agent-p',
        display_name: 'Paid agent',
        estimated_cost: 0.42,
        subscription_usage_computed: true,
        subscription_usage: {
          request_count: 2,
          prompt_tokens: 10,
          completion_tokens: 5,
          total_tokens: 15,
          covered_requests: 2,
          coverage: 1,
          api_equivalent_cost: 0.31,
        },
      },
      { ...base, id: 'agent-z', display_name: 'Zero agent', estimated_cost: 0 },
    ];
    const flows = [
      {
        id: 'flow-p',
        name: 'Paid flow',
        flow_status: 'active',
        execution_stats: {
          total_execs: 2,
          last_seen_at: '2026-09-06T10:00:00Z',
          estimated_cost: 0.77,
        },
      },
    ];
    api = mockApi({
      profile: spendProfile,
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        {
          path: '/api/v1/agents',
          body: () => ({ items, total: 2, limit: 50, offset: 0 }),
        },
        { path: '/api/v1/flows/summary', body: () => flows },
      ],
    });
    localStorage.setItem('preloopAgentKindsHidden', '[]');
    await import('./agents-view');
    setNewConsoleForTest(true);
    const unit = (root: ShadowRoot, name: string): Element =>
      Array.from(
        root.querySelectorAll('tbody tr, .agent-card, .agent-node')
      ).find((el) => el.textContent?.includes(name))!;
    const open = async (mode: string, sort = '') => {
      history.replaceState({}, '', `/console/agents?view=${mode}${sort}`);
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => unit(root, 'Zero agent'), mode);
      await waitUntil(() => unit(root, 'Paid flow'), `${mode} flows`);
      return { host, root };
    };
    const amounts = /0\.42|0\.77|0\.31|0\.73|\$/;
    // Text, titles and labels: everything a reader or assistive tech gets.
    const shown = (root: ShadowRoot): string =>
      [
        root.textContent,
        ...Array.from(root.querySelectorAll('*')).flatMap((el) =>
          Array.from(el.attributes).map((attr) => attr.value)
        ),
      ].join(' ');
    try {
      setConsoleSession({ ...session, permissions: ['view_agents'] });
      for (const mode of ['metrics', 'cards', 'canvas']) {
        const { host, root } = await open(mode);
        // No amount in text, titles, screen reader text or estimates.
        expect(shown(root), mode).not.to.match(amounts);
        expect(
          root.querySelector(
            '[data-testid="card-spend"], [data-testid="canvas-spend"]'
          ),
          mode
        ).to.equal(null);
        if (mode === 'metrics')
          expect(
            unit(root, 'Paid agent').querySelector(
              '[data-testid="spend-absent"]'
            )!.textContent
          ).to.contain('Cost not shown to you');
        // Nothing kept in state either.
        const held = host as unknown as {
          agents: { items: Record<string, unknown>[] };
          flows: Record<string, unknown>[];
        };
        expect(JSON.stringify(held.agents.items), mode).not.to.match(amounts);
        expect(JSON.stringify(held.flows), mode).not.to.match(amounts);
      }
      // Sorting by spend cannot reveal the hidden order: ascending would put
      // the zero first, but hidden figures tie and keep the server's order.
      const sortedRoot = (await open('metrics', '&table.sort=spend')).root;
      const order = Array.from(sortedRoot.querySelectorAll('tbody tr')).map(
        (row) => row.textContent!.replace(/\s+/g, ' ')
      );
      const zero = order.findIndex((text) => text.includes('Zero agent'));
      const paid = order.findIndex((text) => text.includes('Paid agent'));
      expect(paid).to.be.lessThan(zero);
      // Saved pages hold no amount for this reader.
      for (let i = 0; i < localStorage.length; i++)
        expect(
          localStorage.getItem(localStorage.key(i)!) ?? '',
          localStorage.key(i)!
        ).not.to.match(/0\.42|0\.77|0\.31/);

      // Losing view_cost while a page is open drops shown and held figures.
      setConsoleSession({
        ...session,
        permissions: ['view_agents', 'view_cost'],
      });
      const { host, root } = await open('metrics');
      await waitUntil(
        () => unit(root, 'Paid agent')?.textContent?.includes('$0.42'),
        'authorized amount'
      );
      expect(unit(root, 'Zero agent').textContent).to.contain('$0.00');
      expect(unit(root, 'Paid flow').textContent).to.contain('$0.77');
      setConsoleSession({
        ...session,
        permissions: ['view_agents'],
        cache: new ConsoleReadCache({
          person: 'self',
          effectivePerson: 'self',
          account: 'account',
          scope: 'account',
          accessRevision: '2',
        }),
      });
      await waitUntil(
        () =>
          unit(root, 'Paid agent') &&
          unit(root, 'Paid flow') &&
          !amounts.test(shown(root)),
        'amounts dropped after the permission change'
      );
      const held = host as unknown as {
        agents: { items: Record<string, unknown>[] };
        flows: Record<string, unknown>[];
      };
      expect(JSON.stringify(held.agents.items)).not.to.match(amounts);
      expect(JSON.stringify(held.flows)).not.to.match(amounts);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('tells authorized readers unpriced and partial spend from a real zero', async () => {
    const base = {
      agent_kind: 'claude_code',
      lifecycle_state: 'active',
      activity_status: 'idle',
      last_seen_at: '2026-09-06T10:00:00Z',
    };
    const items = [
      {
        ...base,
        id: 'agent-n',
        display_name: 'Unpriced agent',
        total_requests: 2,
        estimated_cost: null,
        cost_unpriced_requests: 2,
      },
      {
        ...base,
        id: 'agent-m',
        display_name: 'Mixed agent',
        total_requests: 2,
        estimated_cost: 0.12,
        cost_unpriced_requests: 1,
      },
      {
        ...base,
        id: 'agent-z',
        display_name: 'Zero agent',
        total_requests: 1,
        estimated_cost: 0,
        cost_unpriced_requests: 0,
      },
      {
        ...base,
        id: 'agent-i',
        display_name: 'Idle agent',
        total_requests: 0,
        estimated_cost: 0,
        cost_unpriced_requests: 0,
      },
      {
        ...base,
        id: 'agent-c',
        display_name: 'Unchecked agent',
        total_requests: 4,
        estimated_cost: 0.5,
        cost_unpriced_requests: null,
      },
    ];
    api = mockApi({
      profile: spendProfile,
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        {
          path: '/api/v1/agents',
          body: () => ({ items, total: items.length, limit: 50, offset: 0 }),
        },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    const unit = (root: ShadowRoot, name: string): Element =>
      Array.from(
        root.querySelectorAll('tbody tr, .agent-card, .agent-node')
      ).find((el) => el.textContent?.includes(name))!;
    try {
      setConsoleSession({
        ...session,
        permissions: ['view_agents', 'view_cost'],
      });
      for (const mode of ['metrics', 'cards', 'canvas']) {
        history.replaceState({}, '', `/console/agents?view=${mode}`);
        const host = await fixture(html`<agents-view></agents-view>`);
        const root = host.shadowRoot!;
        // A saved row can restore the name before the live coverage arrives.
        await waitUntil(
          () =>
            unit(root, 'Unchecked agent')?.querySelector(
              '[data-testid="spend-coverage-unknown"]'
            ),
          `${mode} refreshed coverage`
        );
        const unpriced = unit(root, 'Unpriced agent');
        expect(unpriced.textContent, mode).to.contain('Unpriced');
        expect(unpriced.textContent, mode).not.to.contain('$');
        expect(unpriced.textContent, mode).to.contain(
          '2 requests have no price'
        );
        const mixed = unit(root, 'Mixed agent');
        expect(mixed.textContent, mode).to.contain('≥ $0.12');
        expect(mixed.textContent, mode).to.contain('1 unpriced request');
        expect(unit(root, 'Zero agent').textContent, mode).to.contain('$0.00');
        expect(unit(root, 'Idle agent').textContent, mode).to.contain('$0.00');
        const unchecked = unit(root, 'Unchecked agent').querySelector(
          '[data-testid="spend-coverage-unknown"]'
        )!;
        expect(unchecked.textContent, mode).to.contain('$0.50');
        expect(unchecked.getAttribute('title'), mode).to.contain(
          'coverage not checked'
        );
      }
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('keeps the classic directory for these views when the new console is off', async () => {
    api = mockApi({
      routes: [
        {
          path: '/api/v1/agents',
          body: { items: [], total: 0, limit: 50, offset: 0 },
        },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(false);
    history.replaceState({}, '', '/console/agents?view=cards');
    try {
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => root.querySelector('list-toolbar'));
      expect(root.querySelector('.mode-switch')).to.equal(null);
      expect(root.querySelector('.extensions-entry')).to.not.equal(null);
    } finally {
      resetConsolePreferencesForTest();
    }
  });
  it('keeps the earlier setups one step away from Add an agent', async () => {
    api = mockApi({
      routes: [page(agents, rows), { path: summary, body: {} }],
    });
    await import('./agents-view');
    history.replaceState({}, '', '/console/agents?dialog=add');
    setNewConsoleForTest(true);
    setConsoleSession({
      ...session,
      permissions: [
        ...(session.permissions ?? []),
        'manage_own_agents',
        'view_tools',
        'manage_tools',
      ],
    });
    try {
      const host = await fixture(html`<agents-view></agents-view>`);
      const root = host.shadowRoot!;
      await waitUntil(() => root.querySelector('add-agent'), 'production');
      expect(root.querySelector('preloop-deploy-wizard')).to.equal(null);
      const add = root.querySelector('add-agent')!;
      await waitUntil(() =>
        add.shadowRoot!.querySelector('[data-other-setup]')
      );
      add.shadowRoot!.querySelector<HTMLElement>('[data-other-setup]')!.click();
      await waitUntil(
        () => root.querySelector('preloop-deploy-wizard'),
        'earlier wizard'
      );
      expect(root.querySelector('add-agent')).to.equal(null);
      expect(
        root
          .querySelector('preloop-deploy-wizard')!
          .getAttribute('initial-path')
      ).to.equal('custom');
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('keeps the agent list and its own source filter while selecting onboarding sources', async () => {
    api = mockApi({
      routes: [page(agents, rows), { path: summary, body: {} }],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    setConsoleSession({
      ...session,
      permissions: ['view_agents', 'manage_agents', 'manage_own_agents'],
    });
    try {
      const url = '/console/agents?source=cli';
      history.replaceState({}, '', url);
      const host = await fixture<import('./agents-view').AgentsView>(
        html`<agents-view></agents-view>`
      );
      const root = host.shadowRoot!;
      const inventory =
        root.querySelector<import('./agent-inventory').AgentInventory>(
          'agent-inventory'
        )!;
      await waitUntil(
        () => !!list(inventory.shadowRoot!)?.querySelector('.name a')
      );
      const reads = api.callsTo(agents).length;
      const go = sinon.stub(Router, 'go').returns(true);
      const navigate = async (target: string) => {
        history.replaceState({}, '', target);
        host.onAfterEnter();
        await host.updateComplete;
        await inventory.updateComplete;
      };
      inventory.dispatchEvent(
        new CustomEvent('agents-action', { detail: 'onboard' })
      );
      await navigate(go.lastCall.args[0] as string);
      const wizard = root.querySelector('onboard-agents')!.shadowRoot!;
      expect(wizard.querySelector('input:checked')).to.equal(null);
      wizard.querySelector<HTMLInputElement>('input[name=source]')!.click();
      await navigate(go.lastCall.args[0] as string);
      expect(inventory.address).to.equal(new URL(url, location.origin).href);
      expect(api.callsTo(agents)).to.have.length(reads);
      wizard
        .querySelector('sl-dialog')!
        .dispatchEvent(new CustomEvent('sl-after-hide'));
      expect(go.lastCall.args[0]).to.equal(url);
      await navigate(url);
      expect(root.querySelector('preloop-deploy-wizard')).to.equal(null);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });

  it('opens guided onboarding for ?dialog=onboard and keeps ?onboard= on the classic wizard', async () => {
    api = mockApi({
      routes: [
        page(agents, rows),
        { path: summary, body: {} },
        { path: '/api/v1/agents/discovery-progress', status: 403, body: {} },
      ],
    });
    await import('./agents-view');
    setNewConsoleForTest(true);
    setConsoleSession({
      ...session,
      permissions: ['view_agents', 'manage_agents', 'manage_own_agents'],
    });
    try {
      history.replaceState(
        {},
        '',
        '/console/agents?kind=custom&dialog=onboard'
      );
      let host = await fixture(html`<agents-view></agents-view>`);
      let root = host.shadowRoot!;
      await waitUntil(() => root.querySelector('onboard-agents'), 'guided');
      expect(root.querySelector('preloop-deploy-wizard')).to.equal(null);
      expect(
        root.querySelector('onboard-agents')!.shadowRoot!.textContent
      ).to.contain('See and govern the agents we already run');
      history.replaceState({}, '', '/console/agents?onboard=govern');
      host = await fixture(html`<agents-view></agents-view>`);
      root = host.shadowRoot!;
      await waitUntil(
        () => root.querySelector('preloop-deploy-wizard'),
        'classic'
      );
      expect(root.querySelector('onboard-agents')).to.equal(null);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('keeps connection configuration actions behind their policy permissions', async () => {
    api = mockApi({ routes: [page(connections, [app])] });
    await import('./tools-view');
    history.replaceState({}, '', '/console/agents/connections');
    setNewConsoleForTest(true);
    try {
      for (const permission of [
        'manage_tools',
        'view_policies',
        'manage_policies',
      ]) {
        setConsoleSession({
          ...session,
          permissions: ['view_tools', permission],
        });
        const host = await fixture(html`<tools-view></tools-view>`);
        const menu = host.shadowRoot!.querySelector(
          'connections-view sl-menu'
        )!;
        expect(!!menu.querySelector('[value=import]')).to.equal(
          permission === 'manage_policies'
        );
        expect(!!menu.querySelector('[value=export]')).to.equal(
          permission === 'view_policies'
        );
        host.remove();
      }
      expect(api.callsTo(/policies/)).to.have.length(0);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('discards a pending export and a confirmed import after access changes', async () => {
    api = mockApi({ routes: [page(connections, [app])] });
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    const download = sinon.spy(URL, 'createObjectURL');
    const read = api.stub
      .withArgs(sinon.match(/policies\/export/))
      .returns(pending);
    const choose = sinon.stub(HTMLInputElement.prototype, 'click');
    await import('./tools-view');
    history.replaceState({}, '', '/console/agents/connections');
    setNewConsoleForTest(true);
    setConsoleSession(session);
    try {
      const host = await fixture(html`<tools-view></tools-view>`);
      const menu = host.shadowRoot!.querySelector('connections-view sl-menu')!;
      for (const value of ['export', 'import']) {
        const item = menu.querySelector('[value=' + value + ']');
        expect(item).to.exist;
        menu.dispatchEvent(new CustomEvent('sl-select', { detail: { item } }));
      }
      await waitUntil(() => read.called && choose.called);
      const file = choose.firstCall.thisValue as HTMLInputElement;
      expect(file.type).to.equal('file');
      Object.defineProperty(file, 'files', {
        value: [new File([''], 'configuration.yaml')],
      });
      file.dispatchEvent(new Event('change'));
      await waitUntil(() =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]')
      );
      session.cache.dispose();
      finish(new Response('configuration'));
      await answerConfirmDialog(true);
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => resolve())
      );
      expect(api.callsTo(/policies\/upload/)).to.have.length(0);
      expect(download.called).to.equal(false);
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });
  it('keeps Access and Teams titles and filters with the scoped pager', async () => {
    const source = '/api/v1/access-directory',
      team = '/api/v1/team-directory';
    const result = {
      can_manage: true,
      items: [
        {
          id: 'm:1',
          kind: 'users',
          subject_id: 'one',
          name: 'Member 1',
          source: 'Direct',
          roles: [],
        },
      ],
      next_cursor: null,
      total: 1,
      matched: 1,
    };
    api = mockApi({
      routes: [
        { path: source, body: result },
        { path: team, body: result },
      ],
    });
    await import('./access-directory');
    setConsoleSession(session);
    try {
      for (const teams of [false, true]) {
        history.replaceState(
          {},
          '',
          teams ? '/console/people/teams' : '/console/people/access'
        );
        const host = await fixture(
          html`<access-directory .teams=${teams}></access-directory>`
        );
        const root = host.shadowRoot!;
        await waitUntil(() => !!root.querySelector('console-windowed-list'));
        expect(document.title).to.equal(pageTitle(teams ? 'Teams' : 'Access'));
        expect(root.querySelector('.filters select')).to.equal(null);
        const select = root.querySelector('sl-select[aria-label=Source]')!;
        Object.assign(select, { value: 'unassigned' });
        select.dispatchEvent(new Event('sl-change'));
        await waitUntil(
          () =>
            api
              .callsTo(teams ? team : source)
              .filter((c) => c.search.includes('source=unassigned')).length ===
            2
        );
        host.remove();
      }
    } finally {
      setConsoleSession(null);
    }
  });
  it('agrees the agent count with one, zero, several and a filter', async () => {
    const text = (root: ShadowRoot): string =>
      root.querySelector('.count')!.textContent!.replace(/\s+/g, ' ').trim();
    const cases: [number, number, string, unknown[]][] = [
      [1, 1, '1 of 1 agent', rows.slice(0, 1)],
      [0, 1, '0 of 1 agent', []],
      [3, 5, '3 of 5 agents', rows.slice(0, 3)],
      [0, 0, '', []],
    ];
    for (const [matched, total, expected, items] of cases) {
      api?.restore();
      api = mockApi({
        routes: [
          {
            path: agents,
            body: ({ search }: RecordedCall) =>
              search.includes('count=true')
                ? { total, matched, kinds: [], sources: [], groups: {} }
                : { items, nextCursor: null },
          },
        ],
      });
      const el = await fixture(
        html`<agent-inventory
          .session=${session}
          .actions=${() => []}
        ></agent-inventory>`
      );
      const root = el.shadowRoot!;
      await waitUntil(
        () =>
          root.querySelector('.count') &&
          !root.querySelector('.count sl-skeleton'),
        `count for ${matched} of ${total}`
      );
      expect(text(root)).to.equal(expected);
      el.remove();
      session.cache.dispose();
      session = {
        ...session,
        cache: new ConsoleReadCache(session.cache.scope),
      };
    }
  });
  it('holds a skeleton, not a wrong count, while the count is pending', async () => {
    api = mockApi({ routes: [page(agents, rows.slice(0, 1))] });
    let finish!: (response: Response) => void;
    api.stub
      .withArgs(sinon.match(/agents\/directory\?.*count=true/))
      .callsFake(() => new Promise<Response>((resolve) => (finish = resolve)));
    const el = await fixture(
      html`<agent-inventory
        .session=${session}
        .actions=${() => []}
      ></agent-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!finish && root.querySelector('.count sl-skeleton'));
    expect(root.querySelector('.count')!.textContent).not.to.contain('agent');
    finish(
      new Response(
        JSON.stringify({
          total: 1,
          matched: 1,
          kinds: [],
          sources: [],
          groups: {},
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      )
    );
    await waitUntil(() =>
      root.querySelector('.count')?.textContent?.includes('1 of 1 agent')
    );
    expect(root.querySelector('.count')!.textContent).not.to.contain('agents');
  });
  it('keeps Agents usable when only the discovery summary is refused', async () => {
    // Entitled to Agents, refused the waiting-work summary: the list, its
    // count and the permitted More actions render, and no skeleton is left.
    session.permissions = ['view_agents', 'manage_agents', 'manage_own_agents'];
    api = mockApi({
      routes: [
        page(agents, rows.slice(0, 3), 3),
        {
          path: summary,
          status: 403,
          body: { detail: 'Discovery is unavailable.' },
        },
      ],
    });
    const root = await inventory();
    await waitUntil(() => api.callsTo(summary).length === 1);
    await waitUntil(() => !root.querySelector('.notice.placeholder'));
    expect(root.querySelector('sl-skeleton')).to.equal(null);
    expect(list(root).querySelectorAll('.name a').length).to.equal(3);
    expect(root.querySelector('.count')?.textContent).to.contain('3');
    const items = [...root.querySelectorAll('sl-menu-item')].map((m) =>
      m.getAttribute('value')
    );
    expect(items).to.include.members(['onboard', 'deploy', 'select']);
    // The refused section is left out; the scope and its cache survive.
    expect(root.querySelector('.notice')).to.equal(null);
    expect(root.querySelector('[role=alert]')).to.equal(null);
    expect(session.cache.disposed).to.equal(false);
  });
  it('drops a refused summary so a delayed refresh never reveals it', async () => {
    session.permissions = ['view_agents', 'manage_agents', 'manage_own_agents'];
    const route = {
      path: summary,
      status: 200,
      body: { types: [], definitions: 2 } as unknown,
    };
    api = mockApi({ routes: [page(agents, rows.slice(0, 3), 3), route] });
    const el = await fixture<HTMLElement & { refresh(): void }>(
      html`<agent-inventory
        .session=${session}
        .actions=${() => []}
      ></agent-inventory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.name a'));
    await waitUntil(() =>
      root.querySelector('.notice')?.textContent?.includes('2 extensions')
    );
    route.status = 403;
    route.body = { detail: 'Refused.' };
    el.refresh();
    await waitUntil(() => api.callsTo(summary).length === 2);
    await waitUntil(() => !root.querySelector('.notice'));
    // The next refresh is held: nothing from before the refusal shows.
    let release!: () => void;
    api.stub
      .withArgs(sinon.match((u: unknown) => String(u).includes(summary)))
      .callsFake(async () => {
        await new Promise<void>((r) => (release = r));
        return Response.json({ types: [], definitions: 0 });
      });
    el.refresh();
    await waitUntil(() => !!release);
    await el.updateComplete;
    expect(root.textContent).not.to.contain('2 extensions');
    expect(list(root).querySelectorAll('.name a').length).to.equal(3);
    const items = [...root.querySelectorAll('sl-menu-item')].map((m) =>
      m.getAttribute('value')
    );
    expect(items).to.include.members(['onboard', 'deploy', 'select']);
    release();
    await waitUntil(() => !root.querySelector('.notice'));
    expect(root.textContent).not.to.contain('2 extensions');
  });
  it('keeps waiting work independent of filters and windows forty grouped agents', async () => {
    api = mockApi({
      routes: [
        page(agents, rows, 83),
        {
          path: summary,
          body: {
            types: ['custom'],
            definitions: 2,
            failed: 1,
            missing: 2,
            failed_device: 'b'.repeat(64),
            missing_device: 'a'.repeat(64),
          },
        },
      ],
    });
    const root = await inventory();
    expect(root.querySelectorAll('.notice')).to.have.length(1);
    expect(root.querySelector('.notice a')?.getAttribute('href')).to.include(
      'reviewType=custom'
    );
    const gaps = [
      ...root.querySelectorAll<HTMLAnchorElement>(
        '.notice a[href*="tab=evidence"]'
      ),
    ];
    expect(gaps.map((a) => [a.textContent?.trim(), a.pathname])).to.deep.equal([
      ['1 failed write', '/console/devices/' + 'b'.repeat(64)],
      ['2 missing reports', '/console/devices/' + 'a'.repeat(64)],
    ]);
    expect(root.querySelector('.count')?.textContent).to.contain('83');
    expect(list(root).querySelectorAll('tr.data').length).to.be.lessThan(40);
    button(root, 'Group by kind').click();
    await waitUntil(
      () =>
        api.callsTo(agents).filter((c) => c.search.includes('group=true'))
          .length === 2
    );
    expect(api.callsTo(summary)).to.have.length(1);
    expect(
      api.callsTo(agents).filter((c) => c.search.includes('count=true'))
    ).to.have.length(2);
    session.cache.dispose();
    await waitUntil(() => !root.querySelector('tool-directory-list'));
    expect(root.querySelector('.notice')).to.equal(null);
  });
  it('hides a clear strip and keeps only failed ids selected after flow review', async () => {
    api = mockApi({
      routes: [
        page(agents, rows.slice(0, 2)),
        { path: summary, body: { types: [], definitions: 0 } },
        { path: /offboard-flows$/, body: { flows: [{ name: 'Review flow' }] } },
        {
          method: 'PATCH',
          path: '/api/v1/agents/0',
          body: { lifecycle_state: 'suspended' },
        },
        { method: 'PATCH', path: '/api/v1/agents/1', status: 409 },
      ],
    });
    const root = await inventory();
    expect(root.querySelector('.notice')).to.equal(null);
    root
      .querySelector('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value: 'select' } } })
      );
    await waitUntil(() => !!button(root, 'Select loaded'));
    button(root, 'Select loaded').click();
    await waitUntil(() => root.textContent?.includes('2 selected'));
    button(root, 'Pause').click();
    expect(await answerConfirmDialog(true)).to.include('Review flow');
    await waitUntil(() => root.textContent?.includes('1 confirmed'));
    expect(root.textContent).to.include('1 selected');
    expect(api.callsTo(/offboard-flows$/)).to.have.length(2);
  });
  it('keeps a personal app draft on cancelled OAuth, checks the account, and warns about shared use', async () => {
    const personal = {
      id: 'one',
      name: 'Calendar',
      mode: 'per_member',
      auth: 'oauth',
      state: 'disconnected',
      provider_identity: '',
    };
    const shared = { id: 'two', name: 'Reports', mode: 'shared', auth: 'none' };
    api = mockApi({
      routes: [
        page(connections, [app]),
        {
          path: connections + '/setup',
          body: () => ({
            member: 'self',
            sets: [],
            bound: null,
            slug: null,
            servers: [personal, shared],
          }),
        },
        {
          method: 'POST',
          path: '/api/v1/upstream-connections/one/authorize-token',
          body: { authorize_token: 'synthetic' },
        },
      ],
    });
    const popup = {
      opener: null,
      closed: false,
      location: { href: 'about:blank', replace: sinon.spy() },
      close: sinon.spy(),
    };
    sinon.stub(window, 'open').returns(popup as unknown as Window);
    const el = await fixture(
      html`<connections-view
        .session=${session}
        address="/console/agents/connections?dialog=connect"
      ></connections-view>`
    );
    const root = el.shadowRoot!.querySelector('connect-agent')!.shadowRoot!;
    await waitUntil(
      () => !!root.querySelector('option[value="app:self:editor"]')
    );
    const select = root.querySelector<HTMLSelectElement>(
      'select[data-connection]'
    )!;
    select.value = app.id;
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => api.callsTo(connections + '/setup').length === 2);
    await waitUntil(
      () =>
        !root.querySelector('sl-skeleton') &&
        !button(root, 'Continue').hasAttribute('disabled')
    );
    button(root, 'Continue').click();
    await waitUntil(() => !!button(root, 'Sign in'));
    button(root, 'Sign in').click();
    await waitUntil(() => popup.location.replace.called);
    popup.closed = true;
    await waitUntil(() => root.textContent?.includes('choices are still here'));
    expect(api.callsTo(connections + '/setup').at(-1)?.search).to.include(
      'app%3Aself%3Aeditor'
    );
    popup.closed = false;
    button(root, 'Sign in').click();
    await waitUntil(() => popup.location.replace.calledTwice);
    personal.state = 'connected';
    personal.provider_identity = 'Different account';
    // The popup has already removed the result before the observer runs.
    popup.location.href = location.origin + '/console/tools?connect=one';
    await waitUntil(() => root.textContent?.includes('Different account'));
    expect(root.textContent).not.to.contain('choices are still here');
    expect(api.calls.filter((c) => c.method === 'POST')).to.have.length(2);
    expect(button(root, 'Continue').hasAttribute('disabled')).to.equal(true);
    for (const name of ['Calendar', 'Reports']) {
      const check = root.querySelector('sl-checkbox')!;
      expect(check.textContent).to.contain(name);
      Object.assign(check, { checked: true });
      check.dispatchEvent(new Event('sl-change'));
      await waitUntil(() => !button(root, 'Continue').hasAttribute('disabled'));
      button(root, 'Continue').click();
      if (name === 'Calendar')
        await waitUntil(() => root.textContent?.includes('shared connection'));
    }
    await waitUntil(() => !!button(root, 'Connect an agent'));
    expect(root.textContent).to.include('/mcp/v1');
    expect(api.calls.some((c) => c.path.includes('models'))).to.equal(false);
    button(root, 'Connect an agent').click();
    await waitUntil(() => !!button(root, 'Check connection'));
    expect(
      api.calls.filter((c) => c.method !== 'GET').map((c) => c.path)
    ).to.deep.equal([
      '/api/v1/upstream-connections/one/authorize-token',
      '/api/v1/upstream-connections/one/authorize-token',
    ]);
  });
  describe('Provider assignment and recovery', () => {
    const key = {
      ...app,
      kind: 'key',
      id: 'key:batch',
      agent_id: 'worker',
      tool_set_id: null,
    };
    const provider = {
      id: 'calendar',
      name: 'Calendar',
      auth: 'oauth',
      mode: 'per_member',
      state: 'connected',
    };

    async function wizard(
      machine: boolean,
      service: Record<string, unknown>,
      manager = false,
      setup: Record<string, unknown> = {}
    ): Promise<ShadowRoot> {
      api = mockApi({
        routes: [
          page(connections, [machine ? key : app]),
          {
            path: '/api/v1/effective-access/samples',
            method: 'POST',
            body: { samples: [] },
          },
          {
            path: connections + '/setup',
            body: ({ search }: RecordedCall) => ({
              member: 'self',
              sets: [],
              bound: null,
              slug: null,
              can_preview: manager,
              agent_id:
                machine && search.includes('connection=') ? 'worker' : null,
              servers: [service],
              ...setup,
            }),
          },
        ],
      });
      const el = await fixture(
        html`<connect-agent .session=${session}></connect-agent>`
      );
      const root = el.shadowRoot!;
      const choose = (index: number, value: string): void => {
        const field = root.querySelector<HTMLSelectElement>(
          ['select[data-auth]', 'select[data-connection]'][index]
        )!;
        field.value = value;
        field.dispatchEvent(new Event('change'));
      };
      if (machine) {
        choose(0, 'key');
        await waitUntil(
          () => !!root.querySelector('option[value="key:batch"]')
        );
        choose(1, key.id);
      }
      await waitUntil(() => !button(root, 'Continue').hasAttribute('disabled'));
      button(root, 'Continue').click();
      await waitUntil(() => root.textContent?.includes('Step 2'));
      return root;
    }

    for (const [kind, state, label] of [
      ['key', 'reconnect_required', 'Needs replacement'],
      ['oauth', 'confirmation_required', 'Awaiting administrator confirmation'],
      ['key', 'confirmation_required', 'Provider assignment unavailable'],
      ['other', 'connected', 'Provider assignment unavailable'],
      [undefined, 'connected', 'Provider assignment unavailable'],
    ] as const)
      it(`keeps ${kind} in ${state} out of personal sign-in`, async () => {
        const root = await wizard(
          true,
          {
            ...provider,
            state,
            assignment: 'service',
            credential_kind: kind,
            binding_revision: 'reviewed',
            sign_in_error: 'expired',
            provider_identity: 'Other identity',
          },
          true
        );
        expect(root.textContent)
          .to.include(label)
          .and.not.include('Other identity');
        expect(root.querySelector('sl-checkbox,upstream-connections')).to.be
          .null;
        expect(button(root, 'Sign in') || button(root, 'Retry')).to.be
          .undefined;
        expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
      });

    it('cannot start a personal grant on mixed service metadata', async () => {
      const root = await wizard(false, {
        ...provider,
        credential_kind: 'key',
        binding_revision: 'stale',
      });
      expect(root.textContent).to.include('Provider assignment unavailable');
      expect(root.querySelector('sl-checkbox,upstream-connections')).to.be.null;
      expect(button(root, 'Use another account')).to.be.undefined;
      expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
    });

    it('restarts agent review on a same-version binding or header change', async () => {
      const row = {
        ...provider,
        assignment: 'service',
        credential_kind: 'key',
        revision: 1,
        binding_revision: 'before',
      };
      const root = await wizard(true, row, true);
      expect(root.textContent).to.contain('Dedicated API key · Connected');
      const check = root.querySelector('sl-checkbox')!;
      check.checked = true;
      check.dispatchEvent(new Event('sl-change'));
      await waitUntil(() => !button(root, 'Continue').hasAttribute('disabled'));
      button(root, 'Continue').click();
      await waitUntil(() => !!button(root, 'Connect an agent'));
      row.binding_revision = 'after';
      button(root, 'Connect an agent').click();
      await waitUntil(() => root.textContent?.includes('Review sign-in again'));
      expect(root.querySelector('sl-checkbox')).to.have.property(
        'checked',
        false
      );
      const previews = api.calls.filter((c) => c.method !== 'GET');
      expect(previews).to.not.be.empty;
      for (const call of previews) {
        expect(call.method).to.equal('POST');
        expect(call.path).to.equal('/api/v1/effective-access/samples');
        expect(call.body).to.deep.equal({
          subject: { kind: 'agent', id: 'worker' },
        });
      }
    });

    it('projects expiration and dedicated management without cross-grant Retry', async () => {
      const root = await wizard(
        true,
        {
          ...provider,
          state: 'reconnect_required',
          assignment: 'service',
          sign_in_error: 'expired',
        },
        true
      );
      expect(root.textContent).to.contain('Request expired');
      expect(root.textContent).to.contain('Review agent assignment');
      expect(button(root, 'Retry')).to.be.undefined;
      expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
    });

    it('settles pending personal setup at the next interval without a write', async () => {
      const row = { ...provider, state: 'disconnected', sign_in_error: '' };
      const root = await wizard(false, row);
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        row.state = 'connecting';
        button(root, 'Check sign-in').click();
        for (
          let i = 0;
          i < 12 && !root.textContent?.includes('Sign-in in progress');
          i++
        )
          await clock.tickAsync(10);
        expect(root.textContent).to.contain('Sign-in in progress');
        row.state = 'reconnect_required';
        row.sign_in_error = 'expired';
        await clock.tickAsync(30000);
        for (
          let i = 0;
          i < 12 && !root.textContent?.includes('Request expired');
          i++
        )
          await clock.tickAsync(10);
        expect(root.textContent).to.contain('Request expired');
        expect(button(root, 'Retry')).to.exist;
        expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
      } finally {
        clock.restore();
      }
    });

    for (const [state, label, action] of [
      ['disconnected', 'Not connected', 'Sign in'],
      ['connecting', 'Sign-in in progress', 'Start again'],
      ['reconnect_required', 'Needs sign-in', 'Reconnect'],
      ['expired', 'Status unavailable', ''],
    ])
      it('labels personal ' + state + ' without inventing access', async () => {
        const root = await wizard(false, { ...provider, state });
        expect(root.textContent).to.include(label);
        expect(root.querySelector('sl-checkbox')).to.be.null;
        if (action) expect(button(root, action)).to.exist;
        else
          expect(button(root, 'Sign in') || button(root, 'Reconnect')).to.be
            .undefined;
        expect(button(root, 'Continue')).to.have.property('disabled', true);
        expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
      });

    for (const [assignment, label, ready] of [
      ['unassigned', 'No connection assigned', false],
      ['owner', 'Owner connection', true],
      ['service', 'Dedicated service connection', true],
      ['member', 'awaiting consent', false],
      ['unknown', 'Provider assignment unavailable', false],
      [undefined, 'Provider assignment unavailable', false],
    ] as const)
      it(
        'checks machine ' + String(assignment) + ' independently of the viewer',
        async () => {
          const root = await wizard(
            true,
            { ...provider, assignment, provider_identity: 'Operator grant' },
            true
          );
          expect(root.textContent)
            .to.include(label)
            .and.not.include('Operator grant');
          expect(root.querySelector('upstream-connections')).to.be.null;
          expect(button(root, 'Sign in') || button(root, 'Use another account'))
            .to.be.undefined;
          expect(!!root.querySelector('sl-checkbox')).to.equal(ready);
          if (!ready)
            expect(root.querySelector('a')?.getAttribute('href')).to.equal(
              '/console/agents/connections?identify=key%3Abatch&assign=calendar'
            );
          expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
        }
      );
    it('requires both named consent and a connected grant, with ordinary owner handoff', async () => {
      const s = {
        ...provider,
        assignment: 'member',
        consented: false,
        state: 'disconnected',
      };
      const root = await wizard(true, s);
      expect(root.querySelector('a')).to.be.null;
      s.consented = true;
      button(root, 'Check assignment').click();
      await waitUntil(() => root.textContent?.includes('consent recorded'));
      expect(root.querySelector('sl-checkbox')).to.be.null;
      s.state = 'connected';
      button(root, 'Check assignment').click();
      await waitUntil(() => !!root.querySelector('sl-checkbox'));
      expect(button(root, 'Continue')).to.have.property('disabled', true);
    });
    for (const change of [
      { member: 'other' },
      { slug: 'another-set' },
      { agent_id: null },
    ])
      it(
        'retires machine recovery on changed ' + Object.keys(change)[0],
        async () => {
          const setup = {};
          const root = await wizard(
            true,
            { ...provider, assignment: 'unassigned' },
            true,
            setup
          );
          expect(root.querySelector('a')).to.exist;
          Object.assign(setup, change);
          button(root, 'Check assignment').click();
          await waitUntil(() => !!root.querySelector('[role=alert]'));
          expect(root.querySelector('a, sl-checkbox, sl-copy-button')).to.be
            .null;
          expect(button(root, 'Continue')).to.have.property('disabled', true);
          expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
        }
      );
    for (const field of ['revision', 'provider_identity'] as const)
      it('restarts review after a change of ' + field, async () => {
        const s = { ...provider, provider_identity: 'Account A', revision: 1 };
        const root = await wizard(false, s);
        const check = root.querySelector('sl-checkbox')!;
        check.checked = true;
        check.dispatchEvent(new Event('sl-change'));
        await waitUntil(
          () => !button(root, 'Continue').hasAttribute('disabled')
        );
        button(root, 'Continue').click();
        await waitUntil(() => !!button(root, 'Connect an agent'));
        if (field === 'revision') s.revision++;
        else s.provider_identity = 'Account B';
        button(root, 'Connect an agent').click();
        await waitUntil(() =>
          root.textContent?.includes('Review sign-in again')
        );
        expect(root.querySelector('sl-checkbox')).to.have.property(
          'checked',
          false
        );
        expect(root.querySelector('sl-copy-button')).to.be.null;
        expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
      });

    it('shows only the current active agent through a manager assignment link', async () => {
      let manager = true;
      const row = { ...key, own: false, user_id: 'another' };
      const upstream = '/api/v1/upstream-connections';
      api = mockApi({
        routes: [
          {
            path: connections,
            body: ({ search }: RecordedCall) =>
              search.includes('count=true')
                ? { total: 1, matched: 1, can_manage: manager }
                : { items: [row], nextCursor: null },
          },
          {
            path: '/api/v1/agents/worker',
            body: {
              agent: {
                id: 'worker',
                lifecycle_state: 'active',
                owner_user_id: 'owner',
              },
            },
          },
          {
            path: upstream,
            body: [
              {
                server_id: 'calendar',
                name: 'Calendar',
                can_administer: true,
                state: 'connected',
                auth_type: 'oauth',
              },
            ],
          },
          { path: upstream + '/calendar/members', body: [] },
          {
            path: upstream + '/calendar/assignments/agent/worker',
            body: { mode: 'unassigned' },
          },
        ],
      });
      const el = await fixture(
        html`<connections-view
          .session=${session}
          address="/console/agents/connections?identify=key%3Abatch&assign=calendar"
        ></connections-view>`
      );
      const panel = () =>
        el.shadowRoot!.querySelector('upstream-connections')?.shadowRoot;
      await waitUntil(() => !!panel()?.querySelector('sl-button'));
      expect(panel()?.activeElement).to.have.attribute(
        'data-server',
        'calendar'
      );
      expect(api.callsTo(/assignments\/key/)).to.have.length(0);
      panel()!.querySelector('sl-button')!.click();
      await waitUntil(() => !!panel()?.querySelector('form'));
      manager = false;
      (el as HTMLElement & { refresh: () => void }).refresh();
      await waitUntil(() =>
        el.shadowRoot!.textContent?.includes('assignment unavailable')
      );
      expect(panel()).to.be.undefined;
      manager = true;
      row.state = 'revoked';
      (el as HTMLElement & { refresh: () => void }).refresh();
      await waitUntil(() => api.callsTo(connections).length === 6);
      expect(panel()).to.be.undefined;
      expect(api.calls.every((c) => c.method === 'GET')).to.be.true;
    });
  });

  it('reviews the exact client assignment and rejects a stale binding', async () => {
    const projection = '/api/v1/tool-sets/projection';
    const route = '/api/v1/tool-sets/clients/self/editor';
    api = mockApi({
      routes: [
        {
          path: connections,
          body: ({ search }: RecordedCall) =>
            search.includes('count=true')
              ? { total: 1, matched: 1, can_manage: true }
              : { items: [{ ...app, tool_set_id: null }], nextCursor: null },
        },
        page('/api/v1/tool-sets/directory', [{ id: 'one', name: 'Limited' }]),
        {
          path: projection,
          method: 'POST',
          body: { selected: 1, held: 0, review: 'checked', limits: [] },
        },
        {
          path: '/api/v1/tool-sets/selection/one',
          body: { revision: 'reviewed' },
        },
        { path: /\/samples$/, method: 'POST', body: { samples: [] } },
        { path: route, method: 'PUT', status: 409 },
      ],
    });
    const el = await fixture(
      html`<connections-view .session=${session}></connections-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        !!list(root)?.querySelector('.action button') &&
        !!root.querySelector('effective-access-preview')
    );
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!button(list(root), 'Change tool set'));
    button(list(root), 'Change tool set').click();
    await waitUntil(
      () => !!root.querySelector('sl-dialog sl-option[value=one]')
    );
    const select = root.querySelector('sl-dialog sl-select')!;
    Object.assign(select, { value: 'one' });
    select.dispatchEvent(new Event('sl-change'));
    const save = () => button(root, 'Save access');
    await waitUntil(() => !save().hasAttribute('disabled'));
    expect(api.callsTo(projection)[0].body).to.include({
      kind: 'clients',
      subject_id: 'editor',
      user_id: 'self',
    });
    expect(api.callsTo(/\/samples$/)[0].body).to.deep.include({
      subject: { kind: 'client', id: 'self:editor' },
      tool_set_id: 'one',
      assign: true,
    });
    save().click();
    await waitUntil(() =>
      root.textContent!.includes('Access may have changed')
    );
    expect(save().hasAttribute('disabled')).to.equal(true);
    expect(root.querySelector('what-this-allows')).to.equal(null);
    expect(api.callsTo(route, 'PUT').map((c) => c.body)).to.deep.equal([
      {
        tool_set_id: 'one',
        previous: null,
        review: 'checked',
        revision: 'reviewed',
      },
    ]);
  });
  it('leaves CI identity setup closed until requested in the scoped directory', async () => {
    const routes = ciRoutes();
    routes[1] = page(base + '/directory', []);
    api = mockApi({ routes });
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('.empty'));
    expect(root.querySelector('.empty')!.textContent).to.contain(
      'No CI identities yet.'
    );
    expect(root.querySelector('sl-dialog[open]')).to.be.null;
    expect(api.callsTo('/api/v1/flows/lookup')).to.be.empty;
    expect(button(root, 'Add CI identity')).to.exist;
  });

  it('renders no CI management actions for a viewer or revoked capability', async () => {
    api = mockApi({ routes: ciRoutes(false) });
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.action button'));
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!list(root).querySelector('.details'));
    expect(button(root, 'Add CI identity')).to.equal(undefined);
    expect(button(list(root), 'Issue key')).to.equal(undefined);
    expect(button(list(root), 'Revoke key')).to.equal(undefined);
    expect(api.callsTo(/keys/)).to.have.length(0);
    expect(list(root).textContent).to.include('Expired');
  });
  it('clears preview on repository change and starts with no grant or key selected', async () => {
    api = mockApi({ routes: ciRoutes() });
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!button(root, 'Add CI identity'));
    button(root, 'Add CI identity').click();
    await waitUntil(() => !!root.querySelector('option[value="project"]'));
    expect(root.querySelectorAll(':checked[type=checkbox]')).to.have.length(0);
    const [project, flow] =
      root.querySelectorAll<HTMLSelectElement>('.fields select');
    const name = root.querySelector<HTMLInputElement>('.fields input')!;
    name.value = 'Build';
    name.dispatchEvent(new Event('input'));
    project.value = 'project';
    project.dispatchEvent(new Event('change'));
    await waitUntil(() => !!root.querySelector('option[value="flow"]'));
    flow.value = 'flow';
    flow.dispatchEvent(new Event('change'));
    root.querySelector<HTMLInputElement>('[type=checkbox]')!.click();
    await waitUntil(
      () => !button(root, 'Preview binding').hasAttribute('disabled')
    );
    button(root, 'Preview binding').click();
    await waitUntil(() => root.textContent?.includes('What this allows'));
    const issue = [
      ...root.querySelectorAll<HTMLLabelElement>('.fields label'),
    ].find((label) => label.textContent?.includes('Issue an initial key'))!;
    issue.querySelector('input')!.click();
    await waitUntil(() => !!button(root, 'Preview binding'));
    button(root, 'Preview binding').click();
    await waitUntil(() => !!button(root, 'Create identity and key'));
    expect(
      api.calls.filter(
        (c) => c.method !== 'GET' && !c.path.endsWith('/preview')
      )
    ).to.have.length(0);
    project.value = 'other';
    project.dispatchEvent(new Event('change'));
    await waitUntil(() => !!button(root, 'Preview binding'));
    expect(root.textContent).not.to.include('What this allows');
    expect(button(root, 'Preview binding').hasAttribute('disabled')).to.equal(
      true
    );
    expect(api.callsTo(base + '/directory', 'POST')).to.have.length(0);
  });
  it('does not rotate expired keys or display an issue response after leaving', async () => {
    api = mockApi({ routes: ciRoutes() });
    let finish!: (value: Awaited<ReturnType<typeof ci.issue>>) => void;
    const issue = sinon
      .stub(ci, 'issue')
      .returns(new Promise((resolve) => (finish = resolve)));
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.action button'));
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!button(list(root), 'Issue key'));
    expect(button(list(root), 'Rotate key')).to.equal(undefined);
    button(list(root), 'Issue key').click();
    await waitUntil(() => root.textContent?.includes('What this allows'));
    button(root, 'Issue key').click();
    await waitUntil(() => issue.called);
    el.remove();
    finish({ token: 'never-display', key_id: 'key', secret_note: '' });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(root.textContent).not.to.include('never-display');
    expect(api.callsTo(base + '/preview')).to.have.length(2);
  });
  it('purges saved rows after permission loss and hides waiting work for a member', async () => {
    session.permissions = ['view_agents'];
    const route = page(agents, rows.slice(0, 1));
    api = mockApi({ routes: [route] });
    const root = await inventory();
    expect(api.callsTo(summary)).to.have.length(0);
    expect(button(root, 'Add an agent')).to.equal(undefined);
    route.status = 403;
    (root.host as HTMLElement & { refresh: () => void }).refresh();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('tool-directory-list')).to.equal(null);
    expect(root.textContent).not.to.include('Worker 0');
  });
  it('keeps an empty state and filter recovery separate and preserves the fragment', async () => {
    history.replaceState({}, '', location.pathname + '?state=expired#tools');
    api = mockApi({ routes: [page(connections, [])] });
    const el = await fixture(
      html`<connections-view .session=${session}></connections-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root.querySelector('.empty')?.textContent?.includes('No matches')
    );
    button(root, 'Clear filters').click();
    await waitUntil(() =>
      root.querySelector('.empty')?.textContent?.includes('Connect an app')
    );
    expect(root.querySelector('.empty a')?.getAttribute('href')).to.equal(
      '/console/tools?setup=mcp'
    );
    expect(location.hash).to.equal('#tools');
    expect(root.querySelector('tool-directory-list')).to.equal(null);
    expect(root.querySelector('.count')?.textContent?.trim()).to.equal('');
    expect(root.querySelector('effective-access-preview')).to.equal(null);
  });
  it('verifies only a new call by the same app without replaying it', async () => {
    let calls = 2;
    api = mockApi({
      routes: [
        page(connections, [app]),
        {
          path: connections + '/setup',
          body: () => ({
            member: 'self',
            sets: [],
            bound: null,
            slug: null,
            servers: [],
            last_use: '2026-01-01T00:00:00Z',
            tool_calls: calls,
          }),
        },
      ],
    });
    const el = await fixture(
      html`<connections-view
        .session=${session}
        address="/console/agents/connections?dialog=connect"
      ></connections-view>`
    );
    const root = el.shadowRoot!.querySelector('connect-agent')!.shadowRoot!;
    await waitUntil(
      () => !!root.querySelector('option[value="app:self:editor"]')
    );
    const select = root.querySelector<HTMLSelectElement>(
      'select[data-connection]'
    )!;
    select.value = app.id;
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => api.callsTo(connections + '/setup').length === 2);
    await waitUntil(
      () =>
        !root.querySelector('sl-skeleton') &&
        !button(root, 'Continue').hasAttribute('disabled')
    );
    button(root, 'Continue').click();
    await waitUntil(() => root.textContent?.includes('Step 2'));
    button(root, 'Continue').click();
    await waitUntil(() => !!button(root, 'Connect an agent'));
    button(root, 'Connect an agent').click();
    await waitUntil(() => !!button(root, 'Check connection'));
    button(root, 'Check connection').click();
    await waitUntil(() => root.textContent?.includes('Waiting for a new call'));
    calls++;
    // Coming back from the app is enough: nobody has to press Check again.
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => !!button(root, 'Done'));
    expect(api.calls.filter((c) => c.method !== 'GET')).to.have.length(0);
  });
  it('requires a new use after setup and repeats review on key reassignment', async () => {
    let owner = 'first';
    let seen = '2026-01-01T00:00:00Z';
    const key = { ...app, kind: 'key', id: 'key:existing', agent_id: owner };
    api = mockApi({
      routes: [
        page(connections, [key]),
        {
          path: connections + '/setup',
          body: () => ({
            member: 'self',
            sets: [],
            servers: [],
            slug: null,
            bound: null,
            agent_id: owner,
            checked_at: '2026-02-01T00:00:00Z',
            last_use: seen,
          }),
        },
      ],
    });
    const el = await fixture(
      html`<connections-view
        .session=${session}
        address="/console/agents/connections?dialog=connect"
      ></connections-view>`
    );
    const root = el.shadowRoot!.querySelector('connect-agent')!.shadowRoot!;
    const change = (index: number, value: string): void => {
      const field = root.querySelector<HTMLSelectElement>(
        ['select[data-auth]', 'select[data-connection]'][index]
      )!;
      field.value = value;
      field.dispatchEvent(new Event('change'));
    };
    change(0, 'key');
    await waitUntil(() => !!root.querySelector('option[value="key:existing"]'));
    change(1, key.id);
    await waitUntil(() => !button(root, 'Continue').hasAttribute('disabled'));
    button(root, 'Continue').click();
    await waitUntil(() => root.textContent?.includes('Step 2'));
    button(root, 'Continue').click();
    await waitUntil(() => !!button(root, 'Connect an agent'));
    button(root, 'Connect an agent').click();
    await waitUntil(() => !!button(root, 'Check connection'));
    seen = '2026-01-15T00:00:00Z';
    button(root, 'Check connection').click();
    await waitUntil(() => root.textContent?.includes('Waiting for a new call'));
    owner = 'second';
    seen = '2026-03-01T00:00:00Z';
    button(root, 'Check connection').click();
    await waitUntil(() =>
      root.textContent?.includes('Review the binding again')
    );
    expect(root.textContent).to.contain('Step 2');
    expect(api.calls.some((c) => c.method !== 'GET')).to.equal(false);
  });
  it('rechecks CI permissions and drops a preview when management is withdrawn', async () => {
    const routes = ciRoutes();
    api = mockApi({ routes });
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!list(root)?.querySelector('.action button'));
    list(root).querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() => !!button(list(root), 'Issue key'));
    button(list(root), 'Issue key').click();
    await waitUntil(() => root.textContent?.includes('What this allows'));
    routes[0].body = { ...caps, can_manage: false };
    button(root, 'Issue key').click();
    await waitUntil(() => root.textContent?.includes('View only'));
    expect(root.querySelector('sl-dialog')).to.equal(null);
    expect(api.callsTo(/keys/)).to.have.length(0);
  });
});
