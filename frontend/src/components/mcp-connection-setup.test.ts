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

  it('lets an invited member authorize their own provider identity without showing admin controls', async () => {
    fetch.withArgs('/api/v1/tool-sets').callsFake(async () => json({}, 403));
    const individual = { ...server, connection_mode: 'per_member' as const };
    let state = 'disconnected';
    fetch.withArgs('/api/v1/upstream-connections').callsFake(async () =>
      json([
        {
          server_id: server.id,
          name: server.name,
          auth_type: 'oauth',
          state,
          can_administer: false,
          assignments: [],
        },
      ])
    );
    const profile = {
      ...user,
      permissions: ['view_tools', 'view_mcp_servers'],
    };
    const el = await mount(profile, individual);
    await waitUntil(() =>
      content(el).includes('Your own provider sign-in is needed')
    );
    expect(copy(el)).to.be.null;
    expect(button(el, 'Add a service')).to.be.undefined;
    expect(button(el, 'Refresh discovery')).to.be.undefined;
    expect(el.shadowRoot!.querySelector('upstream-connections')).to.exist;
    expect(el.shadowRoot!.querySelector('a[href="#mcp-setup-tool-sets"]')).to.be
      .null;
    state = 'connected';
    button(el, 'Refresh setup status')!.click();
    await waitUntil(() => copy(el) !== null);
    expect(content(el)).to.contain('Your provider sign-in is authorized');
    expect(el.shadowRoot!.querySelector('code')?.textContent).to.equal(
      location.origin + '/mcp/v1'
    );
  });

  it('treats a denied inventory request as blocked and offers a read retry', async () => {
    const el = await mount(user, null, [], false);
    expect(content(el)).to.contain('service inventory is unavailable');
    expect(button(el, 'Add a service')).to.be.undefined;
    expect(button(el, 'Refresh setup status')).to.exist;
    expect(copy(el)).to.be.null;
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
    fetch
      .withArgs('/api/v1/tool-sets')
      .callsFake(async () => json([readSet, broad]));
    const el = await mount(user, server, [changeTool]);
    await waitUntil(() =>
      content(el).includes('No enabled set with individual tools')
    );
    expect(content(el)).to.contain('No enabled set with individual tools');
    expect(copy(el)).to.be.null;
    el.tools = [];
    await el.updateComplete;
    expect(content(el)).to.contain('No enabled tools found');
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
