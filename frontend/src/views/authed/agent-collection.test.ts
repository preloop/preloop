import { fixture, html, expect, waitUntil } from '@open-wc/testing';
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
          kinds: ['custom'],
          sources: ['cli'],
          groups: { custom: matched },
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
  it('keeps waiting work independent of filters and windows forty grouped agents', async () => {
    api = mockApi({
      routes: [
        page(agents, rows, 83),
        { path: summary, body: { types: ['custom'], definitions: 2 } },
      ],
    });
    const root = await inventory();
    expect(root.querySelectorAll('.notice')).to.have.length(1);
    expect(root.querySelector('.notice a')?.getAttribute('href')).to.include(
      'agent=custom'
    );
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
    const select = root.querySelectorAll('select')[1];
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
    personal.state = 'connected';
    personal.provider_identity = 'Different account';
    button(root, 'Check sign-in').click();
    await waitUntil(() => root.textContent?.includes('Different account'));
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
    expect(api.calls.filter((c) => c.method !== 'GET')).to.have.length(1);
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
    const select = root.querySelectorAll('select')[1];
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
    button(root, 'Check connection').click();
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
      const field = root.querySelectorAll('select')[index];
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
