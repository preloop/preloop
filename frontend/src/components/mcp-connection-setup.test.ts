import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys, sendMouse, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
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

  for (const width of [390, 820]) {
    it(`keeps both native refresh targets through the last reply at ${width}px`, async () => {
      await setViewport({ width, height: 844 });
      await loadShoelaceTokens();
      const el = await mount(user, { ...server, connection_mode: 'shared' });
      await waitUntil(() => content(el).includes(readSet.name));
      const access = { can_manage: true, assignments: [] };
      el.memberAccess = access;
      const action = sinon.spy();
      for (const type of [
        'setup-scan-server',
        'setup-connect-server',
        'setup-personal-action',
      ])
        el.addEventListener(type, action);
      let finish!: (reply: Response) => void;
      fetch
        .withArgs('/api/v1/tool-sets')
        .callsFake(() => new Promise((resolve) => (finish = resolve)));
      const refresh = sinon.spy(() => {
        el.loading = true;
        if (width === 820) {
          // The routed guide clears inventory readiness during the host read.
          el.inventoryReady = false;
          el.memberAccess = null;
        }
      });
      el.addEventListener('setup-refresh', refresh);
      const native = (label: string): HTMLButtonElement =>
        button(el, label)!.shadowRoot!.querySelector('button')!;
      const status = native('Refresh setup status');
      const scan = native('Refresh discovery');
      const rect = (node: HTMLElement): number[] => {
        const { x, y, width, height } = node.getBoundingClientRect();
        return [x, y, width, height];
      };
      status.scrollIntoView({ block: 'center' });
      const before = [rect(status), rect(scan)];
      const checkTargets = (): void => {
        expect([rect(status), rect(scan)]).to.deep.equal(before);
        for (const node of [status, scan]) {
          const [x, y, w, h] = rect(node);
          const root = node.getRootNode() as ShadowRoot;
          const hit = root.elementFromPoint(x + w / 2, y + h / 2);
          // Slotted text is hit-tested as its host when the spinner clears.
          expect(hit === root.host || hit?.closest('button') === node).true;
        }
      };
      status.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => !!finish && el.loading);
      checkTargets();
      expect(status.matches(':focus')).true;
      await sendKeys({ press: 'Shift+Tab' });
      expect(scan.matches(':focus')).true;
      await sendKeys({ press: 'Enter' });
      await sendKeys({ press: 'Tab' });
      expect(status.matches(':focus')).true;
      await sendKeys({ press: 'Space' });
      const [x, y, w, h] = rect(scan);
      await sendMouse({
        type: 'move',
        position: [Math.round(x + w / 2), Math.round(y + h / 2)],
      });
      if (width === 390) await sendMouse({ type: 'down' });
      else {
        scan.focus();
        await sendKeys({ down: 'Space' });
      }
      try {
        if (width === 820) {
          el.inventoryReady = true;
          el.memberAccess = { ...access };
          el.loading = false;
          await el.updateComplete;
          checkTargets();
        }
        finish(json([readSet]));
        await waitUntil(() => el['setStatus'] === 'ready');
        checkTargets();
        el.loading = false;
        await el.updateComplete;
        checkTargets();
      } finally {
        if (width === 390) await sendMouse({ type: 'up' });
        else await sendKeys({ up: 'Space' });
        await setViewport({ width: 1280, height: 900 });
      }
      expect(refresh.callCount).to.equal(1);
      expect(action.callCount).to.equal(0);
      expect(scan.matches(':focus')).true;
      await sendKeys({ press: 'Tab' });
      expect(status.matches(':focus')).true;
      expect(fetch.args.every(([, init]) => (init?.method ?? 'GET') === 'GET'))
        .true;
    });
  }

  for (const change of [
    'unchanged',
    'assignment',
    'missing access',
    'permission',
    'expired',
    'account',
    'membership',
    'missing identity',
    'missing account',
    'expired personal grant',
    'enrollment only',
    'choice',
    'lost inventory',
    'replaced set',
    'denied',
  ]) {
    it(`revalidates completed client activity on refresh (${change})`, async () => {
      const profile = {
        ...user,
        permissions: ['view_tools', 'manage_mcp_servers'],
      };
      const personal = {
        ...server,
        connection_mode: 'per_member' as const,
        member_connection_state: 'connected' as const,
      };
      const el = await mount(
        profile,
        change === 'expired personal grant' ? personal : server
      );
      const access = { can_manage: true, assignments: [] };
      el.memberAccess = access;
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('li:nth-child(2) select'));
      const select = root.querySelector<HTMLSelectElement>(
        'li:nth-child(2) select'
      )!;
      select.value = readSet.slug;
      select.dispatchEvent(new Event('change'));
      await el.updateComplete;
      expect(copy(el)).to.exist;
      const clients = fetch
        .withArgs('/api/v1/connected-mcp-clients')
        .callsFake(async () =>
          json([{ client_name: 'Checked application', user_id: user.id }])
        );
      const check = button(el, 'Check client activity')!;
      check.click();
      await waitUntil(() => !!root.querySelector('dt'));
      const top = check.getBoundingClientRect().top;
      const bottom = el.getBoundingClientRect().bottom;
      let finish!: (response: Response) => void;
      fetch
        .withArgs('/api/v1/tool-sets')
        .callsFake(() => new Promise((resolve) => (finish = resolve)));
      el.addEventListener('setup-refresh', () => {
        el.loading = true;
      });
      button(el, 'Refresh setup status')!.click();
      await el.updateComplete;
      expect(!!root.querySelector('dt, pre, sl-copy-button')).false;
      check.click();
      expect(clients.callCount).to.equal(1);
      if (change === 'unchanged') {
        expect(check.getBoundingClientRect().top).to.equal(top);
        expect(el.getBoundingClientRect().bottom).to.equal(bottom);
      }
      if (change === 'choice') el.serverId = 'other';
      finish(
        change === 'denied'
          ? json({}, 403)
          : json([
              change === 'replaced set'
                ? { ...readSet, id: 'replacement' }
                : readSet,
            ])
      );
      await waitUntil(() => el['setStatus'] !== 'loading');
      expect(!!root.querySelector('dt, pre, sl-copy-button')).false;
      el.user = { ...profile };
      el.memberAccess = { ...access };
      if (change === 'account') el.user.account_id = 'next';
      if (change === 'membership') el.user.id = 'next';
      if (change === 'permission') el.user.permissions = ['view_tools'];
      if (change === 'expired') el.user = null;
      if (change === 'expired personal grant')
        el.servers = [
          {
            ...personal,
            member_connection_state: 'reconnect_required',
            member_sign_in_error: 'expired',
          },
        ];
      if (change === 'missing identity') el.user!.id = '';
      if (change === 'missing account') el.user!.account_id = '';
      if (change === 'enrollment only') el.user!.enroll_only = true;
      if (change === 'lost inventory') el.inventoryReady = false;
      if (change === 'missing access') el.memberAccess = null;
      if (change === 'assignment') el.memberAccess.can_manage = false;
      el.loading = false;
      await el.updateComplete;
      const retained = change === 'unchanged';
      expect(content(el).includes('Checked application')).to.equal(retained);
      expect(clients.callCount).to.equal(1);
      if (retained) {
        await nextFrame();
        expect(check.getBoundingClientRect().top).to.equal(top);
        expect(copy(el)).to.exist;
      } else if (
        [
          'expired',
          'missing identity',
          'missing account',
          'enrollment only',
        ].includes(change)
      ) {
        expect(root.querySelector('ol')).null;
      } else if (change === 'permission') {
        expect(button(el, 'Refresh discovery')).undefined;
      } else if (change === 'expired personal grant') {
        expect(button(el, 'Retry')).to.exist;
        expect(copy(el)).null;
      } else if (
        ['missing access', 'lost inventory', 'denied'].includes(change)
      ) {
        check.click();
        expect(clients.callCount).to.equal(1);
        expect(copy(el)).null;
      }
    });
  }

  it('discards an outstanding client check even if the same access returns', async () => {
    const el = await mount();
    await waitUntil(() => content(el).includes(readSet.name));
    let finish!: (response: Response) => void;
    const clients = fetch
      .withArgs('/api/v1/connected-mcp-clients')
      .callsFake(() => new Promise((resolve) => (finish = resolve)));
    const pending = el['checkClient']();
    await waitUntil(() => !!finish);
    el.addEventListener('setup-refresh', () => {
      el.loading = true;
    });
    button(el, 'Refresh setup status')!.click();
    await waitUntil(() => el['setStatus'] === 'ready');
    el.loading = false;
    await el.updateComplete;
    finish(json([{ client_name: 'Old application', user_id: user.id }]));
    await pending;
    expect(el['clients']).null;
    expect(clients.callCount).to.equal(1);
  });

  it('keeps individual discovery gated while rechecking management and personal Retry independent', async () => {
    const el = await mount(user, {
      ...server,
      connection_mode: 'per_member',
      member_connection_state: 'reconnect_required',
      member_sign_in_error: 'expired',
    });
    el.memberAccess = { can_manage: true, assignments: [] };
    await waitUntil(() => button(el, 'Refresh discovery'));
    const scan = button(el, 'Refresh discovery')!;
    const action = sinon.spy();
    for (const type of [
      'setup-scan-server',
      'setup-connect-server',
      'setup-personal-action',
    ])
      el.addEventListener(type, action);
    let finish!: (response: Response) => void;
    fetch
      .withArgs('/api/v1/tool-sets')
      .callsFake(() => new Promise((resolve) => (finish = resolve)));
    button(el, 'Refresh setup status')!.click();
    await el.updateComplete;
    expect(scan.isConnected).false;
    scan.click();
    el.memberAccess = { can_manage: false, assignments: [] };
    finish(json({}, 403));
    await waitUntil(() => el['setStatus'] === 'denied');
    expect(button(el, 'Refresh discovery')).undefined;
    expect(button(el, 'Retry')).to.exist;
    expect(copy(el)).null;
    expect(action.callCount).to.equal(0);
    expect(fetch.args.every(([, init]) => (init?.method ?? 'GET') === 'GET'))
      .true;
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

  it('asks for a service before it says anything about its tools', async () => {
    const el = await mount(user, null, []);
    el.servers = [server];
    await waitUntil(() => content(el).includes('Choose a service in step 1'));
    expect(content(el)).not.to.contain('No enabled tools found');
    expect(content(el)).not.to.contain('No enabled set with individual tools');
    expect(content(el)).not.to.contain('Saved tool set for this client');
    // A set can still be made before the service is chosen.
    await waitUntil(() => content(el).includes('Open Tool sets'));
    expect(content(el)).not.to.contain('No enabled set with');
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
