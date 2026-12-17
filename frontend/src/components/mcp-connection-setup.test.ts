import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './mcp-connection-setup';
import type { McpConnectionSetup } from './mcp-connection-setup';
import type { UserProfile } from '../api';
import type { MCPServer } from './mcp-server-card';
import type { ToolWithRules } from './tools-editor-component';
import type { ToolSet } from '../services/tool-sets';

const user: UserProfile = {
  id: '00000000-0000-4000-8000-000000000001',
  username: 'member',
  email: 'member@example.com',
  account_id: 'account',
  email_verified: true,
  team_ids: [],
};
const server: MCPServer = {
  id: 'service',
  name: 'Example service',
  url: 'https://service.example.com/mcp',
  status: 'active',
  auth_type: 'oauth',
  connection_state: 'connected',
  transport: 'http-streaming',
  created_at: '',
  updated_at: '',
};
const readTool: ToolWithRules = {
  name: 'example_list_items',
  upstream_name: 'list_items',
  source: 'mcp',
  source_id: server.id,
  source_name: server.name,
  description: 'List synthetic items',
  schema: {},
  is_enabled: true,
  read_only_hint: true,
  approval_workflow_id: null,
  has_approval_condition: false,
  config_id: null,
};
const changeTool: ToolWithRules = {
  ...readTool,
  name: 'example_change_item',
  upstream_name: 'change_item',
  read_only_hint: false,
};
const readSet: ToolSet = {
  id: 'read-set',
  name: 'Example readers',
  slug: 'example-readers',
  description: '',
  read_only: true,
  enabled: true,
  include_builtins: false,
  bound_callers: [],
  members: [
    { mcp_server_id: server.id, tool_name: 'list_items' },
    { mcp_server_id: server.id, tool_name: 'change_item' },
  ],
};

describe('MCP connection setup', () => {
  let fetch: sinon.SinonStub;
  const json = (body: unknown, status = 200): Response =>
    new Response(JSON.stringify(body), { status });
  const button = (
    el: McpConnectionSetup,
    label: string
  ): HTMLElement | undefined =>
    [...el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')].find(
      (element) => element.textContent?.trim() === label
    );
  const copy = (el: McpConnectionSetup): HTMLElement | null =>
    el.shadowRoot!.querySelector('sl-copy-button');
  const content = (el: McpConnectionSetup): string =>
    (el.shadowRoot!.textContent || '').replace(/\s+/g, ' ');
  const mount = (
    profile = user,
    selected: MCPServer | null = server,
    tools = [readTool, changeTool],
    inventoryReady = true
  ): Promise<McpConnectionSetup> =>
    fixture(
      html`<mcp-connection-setup
        .user=${profile}
        .servers=${selected ? [selected] : []}
        .serverId=${selected?.id ?? ''}
        .inventoryReady=${inventoryReady}
        .tools=${tools}
      ></mcp-connection-setup>`
    );

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic-access-token');
    fetch = sinon.stub(window, 'fetch').resolves(json({}, 404));
    fetch.withArgs('/api/v1/tool-sets').callsFake(async () => json([readSet]));
    fetch
      .withArgs('/api/v1/upstream-connections')
      .callsFake(async () => json([]));
  });

  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('lets a fresh OSS administrator add a service without inventing scope', async () => {
    const el = await mount(user, null, []);
    const add = sinon.spy();
    el.addEventListener('setup-add-server', add);
    button(el, 'Add a service')!.click();
    expect(add.calledOnce).to.equal(true);
    expect(content(el)).to.contain('No service added yet');
    expect(copy(el)).to.be.null;
    expect(
      fetch.args.every(
        ([, options]) => !options?.method || options.method === 'GET'
      )
    ).to.equal(true);
  });

  it('offers Retry for a failed personal sign-in with healthy discovery', async () => {
    const el = await mount(user, {
      ...server,
      auth_type: 'oauth',
      connection_mode: 'per_member',
      member_connection_state: 'reconnect_required',
      member_sign_in_error: 'access_denied',
    });
    await waitUntil(() => content(el).includes('Sign-in not completed'));
    expect(content(el)).to.contain('access_denied');
    expect(button(el, 'Retry')).to.exist;
  });

  it('lets an invited member authorize their own provider identity without showing admin controls', async () => {
    fetch.withArgs('/api/v1/tool-sets').callsFake(async () => json({}, 403));
    const individual = {
      ...server,
      auth_type: 'bearer',
      connection_mode: 'per_member' as const,
      member_connection_state: 'disconnected' as const,
    };
    let state: 'disconnected' | 'connected' = 'disconnected';
    const connections = '/api/v1/upstream-connections';
    const filtered = connections + '?server_id=' + server.id;
    fetch
      .withArgs(
        sinon.match((url: string) => url === connections || url === filtered)
      )
      .callsFake(async () =>
        json([
          {
            server_id: server.id,
            name: server.name,
            auth_type: individual.auth_type,
            state,
            can_administer: false,
            assignments: [],
          },
        ])
      );
    fetch
      .withArgs('/api/v1/upstream-connections/' + server.id + '/token')
      .callsFake(async () => {
        state = 'connected';
        return new Response(null, { status: 204 });
      });
    fetch
      .withArgs('/api/v1/upstream-connections/' + server.id)
      .callsFake(async () => {
        state = 'disconnected';
        return new Response(null, { status: 204 });
      });
    const profile = {
      ...user,
      permissions: ['view_tools', 'view_mcp_servers'],
    };
    const el = await mount(profile, individual);
    el.addEventListener('member-connections-changed', () => {
      el.servers = [{ ...individual, member_connection_state: state }];
    });
    await waitUntil(() => content(el).includes('Not connected'));
    expect(copy(el)).to.be.null;
    expect(button(el, 'Add a service')).to.be.undefined;
    expect(button(el, 'Refresh discovery')).to.be.undefined;
    expect(el.shadowRoot!.querySelector('upstream-connections')).to.be.null;
    expect(fetch.withArgs('/api/v1/upstream-connections').callCount).to.equal(
      0
    );
    expect(el.shadowRoot!.querySelector('a[href="#mcp-setup-tool-sets"]')).to.be
      .null;
    const openPersonalDialog = async () => {
      button(
        el,
        state === 'connected' ? 'Manage my provider sign-in' : 'Sign in'
      )!.click();
      await el.updateComplete;
      const panel = el.shadowRoot!.querySelector('upstream-connections')!;
      await waitUntil(() => !!panel.shadowRoot!.querySelector('sl-button'));
      expect(fetch.withArgs(filtered).called).to.equal(true);
      return panel.shadowRoot!;
    };
    const closePersonalDialog = async () => {
      const dialog = el.shadowRoot!.querySelector(
        'sl-dialog'
      ) as HTMLElement & { hide(): Promise<void> };
      await dialog.hide();
    };
    const connect = await openPersonalDialog();
    connect.querySelector('sl-button')!.click();
    await waitUntil(() => !!connect.querySelector('input'));
    connect.querySelector('input')!.value = 'synthetic-provider-token';
    connect
      .querySelector('form')!
      .dispatchEvent(new SubmitEvent('submit', { cancelable: true }));
    await waitUntil(() => connect.textContent!.includes('Reconnect'));
    await closePersonalDialog();
    await waitUntil(() => copy(el) !== null);
    expect(content(el)).to.contain('Your connection · Connected');
    expect(el.shadowRoot!.querySelector('code')?.textContent).to.equal(
      location.origin + '/mcp/v1'
    );
    Object.assign(el, { assignedSlug: 'support' });
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('code')?.textContent).to.equal(
      location.origin + '/mcp/v1/sets/support'
    );
    const disconnect = await openPersonalDialog();
    [...disconnect.querySelectorAll('sl-button')]
      .find((item) => item.textContent?.trim() === 'Disconnect')!
      .click();
    await waitUntil(() => disconnect.textContent!.includes('Not connected'));
    await closePersonalDialog();
    await waitUntil(() =>
      content(el).includes('Authorize your own provider sign-in first')
    );
    expect(copy(el)).to.be.null;
  });

  it('treats a denied inventory request as blocked and offers a read retry', async () => {
    const el = await mount(user, null, [], false);
    expect(content(el)).to.contain('service inventory is unavailable');
    expect(button(el, 'Add a service')).to.be.undefined;
    expect(button(el, 'Refresh setup status')).to.exist;
    expect(copy(el)).to.be.null;
  });

  for (const change of ['server', 'member', 'inventory']) {
    it(`closes the old personal panel on a change of ${change}`, async () => {
      const el = await mount(user, {
        ...server,
        connection_mode: 'per_member',
        member_connection_state: 'connected',
      });
      button(el, 'Manage my provider sign-in')!.click();
      await el.updateComplete;
      const panel = () => el.shadowRoot!.querySelector('upstream-connections');
      expect(panel()).to.exist;
      if (change === 'server') el.serverId = 'other';
      if (change === 'member') el.user = { ...user, id: 'other' };
      if (change === 'inventory') el.inventoryReady = false;
      await el.updateComplete;
      expect(panel()).to.be.null;
    });
  }

  it('can retry without waiting for the abandoned callback to expire', async () => {
    const el = await mount(
      user,
      {
        ...server,
        status: 'error',
        connection_state: 'connecting',
        last_error: 'Sign-in not completed. Dynamic registration (DCR).',
      },
      []
    );
    expect(content(el)).to.contain(
      'Sign-in not completed. Dynamic registration (DCR).'
    );
    const retry = sinon.spy();
    el.addEventListener('setup-connect-server', retry);
    button(el, 'Retry')!.click();
    expect(retry.firstCall.args[0].detail).to.equal(server.id);
  });

  it('keeps a failed provider sign-in on the saved service', async () => {
    const el = await mount(user, {
      ...server,
      connection_state: 'reconnect_required',
    });
    const retry = sinon.spy();
    el.addEventListener('setup-connect-server', retry);
    button(el, 'Start discovery sign-in')!.click();
    expect(retry.firstCall.args[0].detail).to.equal(server.id);
    expect(content(el)).to.contain(
      'provider sign-in is required before discovery'
    );
    expect(copy(el)).to.be.null;
  });

  it('excludes zero-tool and whole-server scopes and copies scoped MCP-only configuration', async () => {
    const broad: ToolSet = {
      ...readSet,
      name: 'Whole server',
      slug: 'whole-server',
      members: [{ mcp_server_id: server.id, tool_name: null }],
    };
    const mixed: ToolSet = {
      ...readSet,
      name: 'Multiple services',
      slug: 'multiple-services',
      members: [
        ...readSet.members,
        { mcp_server_id: 'other', tool_name: 'list_items' },
      ],
    };
    const builtin: ToolSet = {
      ...mixed,
      slug: 'mixed-builtins',
      members: [
        ...readSet.members,
        { mcp_server_id: null, tool_name: 'search_issues' },
      ],
    };
    fetch
      .withArgs('/api/v1/tool-sets')
      .callsFake(async () => json([readSet, broad, mixed, builtin]));
    const el = await mount(user, server, [changeTool]);
    await waitUntil(() =>
      content(el).includes('No enabled set with individual tools')
    );
    expect(content(el)).to.contain('No enabled set with individual tools');
    expect(copy(el)).to.be.null;
    el.tools = [];
    await el.updateComplete;
    expect(content(el)).to.contain('No enabled tools found');
    expect(content(el)).to.contain('Enable or discover at least one tool');
    el.tools = [readTool, changeTool];
    await el.updateComplete;
    const select = [...el.shadowRoot!.querySelectorAll('select')].find((item) =>
      [...item.options].some((option) => option.value === readSet.slug)
    )!;
    expect(select).to.exist;
    expect([...select.options].map((o) => o.value)).to.deep.equal([
      '',
      readSet.slug,
    ]);
    expect(copy(el)).to.be.null;
    expect(content(el)).to.contain('Choose a scoped set in Limit tool access');
    select.value = readSet.slug;
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('code')?.textContent).to.equal(
      location.origin + '/mcp/v1/sets/example-readers'
    );
    expect(content(el)).to.contain('needs no model routing or Preloop CLI');
    expect(fetch.args.some(([url]) => String(url).includes('ai-models'))).to.be
      .false;
  });

  it('excludes a selection whose only readable tool is explicitly denied', async () => {
    fetch.withArgs('/api/v1/tool-sets').callsFake(async () =>
      json([
        {
          ...readSet,
          rules: [
            {
              mcp_server_id: server.id,
              tool_name: readTool.upstream_name,
              decision: 'deny',
            },
          ],
        },
      ])
    );
    const el = await mount();
    await waitUntil(() => !content(el).includes('Checking tool set access'));
    expect(content(el)).to.include('No enabled set with individual tools');
    expect(copy(el)).to.be.null;
  });

  it('recovers from a transient tool-set error on refresh', async () => {
    let fail = true;
    fetch
      .withArgs('/api/v1/tool-sets')
      .callsFake(async () => (fail ? json({}, 503) : json([readSet])));
    const el = await mount();
    await waitUntil(() =>
      content(el).includes('tool sets could not be loaded')
    );
    expect(copy(el)).to.be.null;
    fail = false;
    button(el, 'Refresh setup status')!.click();
    await waitUntil(() => content(el).includes(readSet.name));
    expect(content(el)).not.to.contain('tool sets could not be loaded');
  });

  for (const change of ['service', 'account']) {
    it(`ignores client activity from a previous ${change}`, async () => {
      let finish!: (response: Response) => void;
      fetch
        .withArgs('/api/v1/connected-mcp-clients')
        .callsFake(() => new Promise((resolve) => (finish = resolve)));
      const el = await mount();
      const pending = el['checkClient']();
      await waitUntil(() => !!finish);
      if (change === 'service') el.serverId = 'next';
      else el.user = { ...user, account_id: 'next' };
      await el.updateComplete;
      finish(json([{ client_name: 'Old client', user_id: user.id }]));
      await pending;
      expect(el['clients']).to.equal(null);
    });
  }

  it('recovers from a temporary client activity failure on retry', async () => {
    let fail = true;
    fetch
      .withArgs('/api/v1/connected-mcp-clients')
      .callsFake(async () => (fail ? json({}, 503) : json([])));
    const el = await mount();
    button(el, 'Check client activity')!.click();
    await waitUntil(() =>
      content(el).includes('client activity could not be loaded')
    );
    fail = false;
    button(el, 'Check client activity')!.click();
    await waitUntil(() => content(el).includes('No authorized client found'));
    expect(content(el)).not.to.contain('client activity could not be loaded');
  });

  it('separates authorization from verified client activity and keeps other members out', async () => {
    const current = {
      client_id: 'example-client',
      client_name: 'Example client',
      user_id: user.id,
      first_use: null as string | null,
      tool_calls: 0,
    };
    fetch
      .withArgs('/api/v1/connected-mcp-clients')
      .callsFake(async () =>
        json([
          current,
          { ...current, client_name: 'Unrelated client', user_id: 'other' },
        ])
      );
    const el = await mount();
    button(el, 'Check client activity')!.click();
    await waitUntil(() => content(el).includes('Authorized · unverified'));
    expect(content(el)).not.to.contain('Unrelated client');
    expect(content(el)).not.to.contain('Connection verified');
    current.first_use = '2026-01-01T10:00:00Z';
    current.tool_calls = 1;
    button(el, 'Check client activity')!.click();
    await waitUntil(() => content(el).includes('Connection verified'));
    expect(el.shadowRoot!.querySelector('a[href*="event_type=tool_call"]')).to
      .exist;
    expect(
      fetch.args.every(
        ([, options]) => !options?.method || options.method === 'GET'
      )
    ).to.equal(true);
  });
});
