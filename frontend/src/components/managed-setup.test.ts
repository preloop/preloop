import {
  expect,
  fixture,
  html,
  oneEvent,
  nextFrame,
  waitUntil,
} from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import type { LitElement } from 'lit';
import { invalidateUserProfileCache } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  mockApi,
  type MockApi,
  type RecordedCall,
} from '../test-helpers/capability-api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { ConnectAgent } from '../views/authed/connect-agent';
import { addActionsFor } from './console-launchers';
import { navigationTree } from './console-navigation';
import './add-agent';
import './connection-setup-page';
import { mcpSetupCommand } from './mcp-setup-dialog';
import './tool-sets-panel';
import '../views/authed/connect-agent';

const docs = {
  id: 'selection',
  name: 'Documents',
  slug: 'docs',
  enabled: true,
  include_builtins: false,
  members: [{ mcp_server_id: 'service', tool_name: 'list_items' }],
  assigned: 0,
  whole: 0,
  selected: 1,
};
const selected = 'sl-select[label="Tool set"]';
const registration = '.wizard-actions [variant="primary"]';

function edit(root: ShadowRoot, selector: string, value: string): void {
  const field = root.querySelector<HTMLInputElement>(selector)!;
  field.value = value;
  field.dispatchEvent(
    new Event(
      field.localName === 'sl-select'
        ? 'sl-change'
        : field.localName === 'select'
          ? 'change'
          : 'sl-input'
    )
  );
}

async function custom(root: ShadowRoot): Promise<ShadowRoot> {
  edit(root, 'sl-select[label="Agent"]', 'custom');
  await waitUntil(() => root.querySelector('preloop-deploy-wizard'));
  return root.querySelector('preloop-deploy-wizard')!.shadowRoot!;
}

describe('Managed setup across console entry points', () => {
  let clipboard: sinon.SinonStub;
  let api: MockApi, session: ConsoleSession;
  let permissions: string[], account: string, available: boolean;
  const path = '/api/v1/agents/connections';
  const page = ({ search }: RecordedCall): unknown =>
    search.includes('count=true')
      ? { total: 1, matched: 1, can_manage: true }
      : { items: [docs], nextCursor: null };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    invalidateUserProfileCache();
    available = true;
    docs.enabled = true;
    clipboard = sinon.stub(navigator.clipboard, 'writeText').resolves();
    account = 'account';
    permissions = ['manage_own_agents', 'manage_account', 'view_tools'];
    session = {
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account,
        scope: 'own',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    setNewConsoleForTest(true);
    api = mockApi({
      routes: [
        {
          path: '/api/v1/auth/users/me',
          body: () => ({ id: 'self', account_id: account, permissions }),
        },
        {
          path: '/api/v1/account/details',
          body: { organization_name: 'Workspace' },
        },
        { path: '/api/v1/ai-models', body: [] },
        {
          path: '/api/v1/tool-sets/mine',
          body: { can_manage: true, assignments: [] },
        },
        { path: '/api/v1/tool-sets/directory', body: page },
        { path: '/api/v1/tool-sets/selection/selection', body: () => docs },
        { path: '/api/v1/tool-sets', body: () => (available ? [docs] : []) },
        {
          path: '/api/v1/tool-sets/callers',
          body: [{ id: 'owner', name: 'Team member', kind: 'users' }],
        },
        {
          path: '/api/v1/mcp-servers',
          body: [{ id: 'service', name: 'Service', status: 'active' }],
        },
        {
          path: '/api/v1/tools/summary',
          body: [
            // The server marks each tool against the caller's assigned sets.
            { source: 'builtin', name: 'list_projects', in_tool_sets: false },
            {
              source: 'mcp',
              source_id: 'service',
              is_enabled: true,
              name: 'list_items',
              upstream_name: 'list_items',
              in_tool_sets: true,
            },
          ],
        },
        { path: '/api/v1/tools', body: [] },
        { path: '/api/v1/upstream-connections', body: [] },
        {
          path,
          body: ({ search }: RecordedCall) => ({
            items: search.includes('kind=key')
              ? [
                  {
                    id: 'key:binding',
                    name: 'Existing',
                    subject: 'Agent',
                    state: 'active',
                    agent_id: 'agent',
                    user_id: 'self',
                    own: true,
                    kind: 'key',
                    tool_set_id: docs.id,
                  },
                ]
              : [],
            nextCursor: null,
            total: 1,
            matched: 1,
          }),
        },
        {
          path: path + '/setup',
          body: ({ search }: RecordedCall) => ({
            member: 'self',
            bound: search.includes('connection=') ? docs.id : null,
            agent_id: search.includes('connection=') ? 'agent' : null,
            sets: [docs],
            can_preview: search.includes('selection='),
            servers: [],
            slug:
              available &&
              (search.includes('selection=') || search.includes('connection='))
                ? docs.slug
                : null,
          }),
        },
      ],
    });
  });
  afterEach(async () => {
    const writes = api.calls.filter((c) => c.method !== 'GET');
    api.restore();
    clipboard.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    invalidateUserProfileCache();
    localStorage.removeItem('accessToken');
    await setViewport({ width: 1280, height: 900 });
    expect(writes.map((c) => c.path)).to.deep.equal([]);
  });

  async function dialog(slug = ''): Promise<ShadowRoot> {
    const host = await fixture(
      html`<mcp-setup-dialog
        open
        .setSlug=${slug}
        .setId=${slug ? docs.id : ''}
      ></mcp-setup-dialog>`
    );
    return host.shadowRoot!;
  }

  async function toggle(root: ShadowRoot, enabled = true): Promise<void> {
    const control = root.querySelector<HTMLInputElement>('sl-switch')!;
    expect(control.checked).to.equal(!enabled);
    const more = control.closest('details');
    if (more && !more.open) {
      more.open = true;
      await nextFrame();
    }
    control.focus();
    await sendKeys({ press: 'Space' });
    await waitUntil(() => control.checked === enabled);
  }

  async function copied(root: ShadowRoot, label: string): Promise<string> {
    const control = root.querySelector<HTMLInputElement>(
      'sl-copy-button[copy-label="' + label + '"]'
    )!;
    const index = clipboard.callCount;
    control.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => clipboard.callCount === index + 1);
    expect(clipboard.lastCall.args[0]).to.equal(control.value);
    return control.value;
  }

  async function connect(): Promise<ShadowRoot> {
    const host = await fixture<ConnectAgent>(
      html`<connect-agent .session=${session}></connect-agent>`
    );
    await waitUntil(() => host.shadowRoot?.querySelector('sl-switch'));
    return host.shadowRoot!;
  }

  async function advance(root: ShadowRoot, step: number): Promise<void> {
    root.querySelector<HTMLElement>('footer [variant="primary"]')!.click();
    await waitUntil(() =>
      root.querySelector('.steps')?.textContent?.includes('Step ' + step)
    );
  }

  const baseUrl = location.origin + '/mcp/v1';
  const scoped = baseUrl + '/sets/docs';
  const clients = [
    'other',
    'claude-code',
    'codex-cli',
    'cursor',
    'gemini-cli',
    'vscode',
    'claude-connector',
  ];
  function checkCommand(client: string, command: string, url: string): void {
    expect(command).not.to.match(/Bearer|Authorization|API_KEY/i);
    if (client === 'cursor') {
      const encoded = command.match(/config=([^']+)/)![1];
      expect(JSON.parse(atob(decodeURIComponent(encoded)))).to.deep.equal({
        url,
      });
    } else if (client === 'vscode') {
      expect(JSON.parse(command.match(/\{.*\}/)![0])).to.deep.equal({
        name: 'preloop',
        type: 'http',
        url,
      });
    } else if (client === 'other' || client === 'claude-connector') {
      expect(command).to.equal(url);
    } else {
      expect(command).to.include(url);
      if (client === 'codex-cli')
        expect(command).to.include('codex mcp login preloop');
      if (client === 'claude-code')
        expect(command).to.include('--scope project');
    }
  }

  it('uses the reviewed personal URL in every copied setup, including encoded installs', async () => {
    const root = await connect();
    await toggle(root);
    for (const client of clients) {
      edit(root, 'select:has(option[value="cursor"])', client);
      // No server needs a sign-in, so the command follows the choice.
      await advance(root, 2);
      const url = baseUrl + '/discovery';
      const code = root.querySelector('pre')?.textContent;
      if (code) expect(await copied(root, 'Copy setup command')).to.equal(code);
      else {
        expect(await copied(root, 'Copy endpoint')).to.equal(url);
        expect(root.querySelector('code')?.textContent).to.equal(url);
      }
      expect(root.textContent).not.to.include('What this allows');
      expect(root.textContent).not.to.include('Cannot tell yet');
      checkCommand(client, code || url, url);
      expect(root.textContent)
        .to.include('search_tools')
        .and.include('call_tool');
      root.querySelector<HTMLElement>('footer sl-button')!.click();
      await waitUntil(() =>
        root.querySelector('.steps')?.textContent?.includes('Step 1')
      );
    }
    edit(root, 'select:has(option[value="cursor"])', 'other');
    await toggle(root, false);
    await advance(root, 2);
    expect(await copied(root, 'Copy endpoint')).to.equal(baseUrl);
  });

  it('keeps an existing binding scoped, never starts registration, and refuses a missing set', async () => {
    const root = await connect();
    await toggle(root);
    edit(root, 'select[data-auth]', 'key');
    await waitUntil(() => root.querySelector('option[value="key:binding"]'));
    edit(root, 'select:has(option[value="key:binding"])', 'key:binding');
    await waitUntil(() => root.querySelector('sl-switch'));
    expect(
      root.querySelector('select:has(option[value="selection"])')
    ).to.have.property('disabled', true);
    expect(root.querySelector('[data-managed]')).to.be.null;
    await toggle(root);
    await advance(root, 2);
    await advance(root, 3);
    expect(root.textContent).to.include('Cannot tell yet');
    await advance(root, 4);
    expect(await copied(root, 'Copy endpoint')).to.equal(scoped + '/discovery');
    expect(root.querySelector('pre')).to.be.null;
    available = false;
    root.querySelector<HTMLElement>('footer [variant=primary]')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
    available = true;
    root.querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    await waitUntil(() => root.querySelector('sl-copy-button,sl-switch'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
    expect(root.querySelector('sl-switch')).to.have.property('checked', false);
  });

  it('discards the previous account’s setup immediately on disposal', async () => {
    const root = await connect();
    await toggle(root);
    session.cache.dispose();
    await waitUntil(() => !root.querySelector('sl-dialog'));
  });

  it('resets the URL when the assignment or managed owner changes', async () => {
    const root = await connect();
    await toggle(root);
    edit(root, 'select:has(option[value="selection"])', docs.id);
    await waitUntil(
      () => root.querySelector<HTMLInputElement>('sl-switch')?.checked === false
    );
    await toggle(root);
    root.querySelector<HTMLElement>('[data-managed]')!.click();
    const wizard = () =>
      root.querySelector('preloop-deploy-wizard')?.shadowRoot;
    await waitUntil(
      () =>
        wizard()?.querySelector<HTMLInputElement>(selected)?.value === docs.id
    );
    expect(wizard()!.querySelector('section.notice')!.textContent).to.include(
      scoped + '/discovery'
    );
    edit(wizard()!, '[label=Owner]', 'owner');
    await waitUntil(
      () =>
        !wizard()!
          .querySelector('section.notice')
          ?.textContent?.includes('/discovery')
    );
    expect(wizard()!.querySelector('section.notice')!.textContent).to.include(
      scoped
    );
  });

  it('keeps the expanded tool set URL, tooltip, clipboard and wizard together until collapse', async () => {
    const panel = await fixture(
      html`<tool-sets-panel .session=${session}></tool-sets-panel>`
    );
    const host =
      panel.shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    const list = () => host.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('.action button'));
    const expand = (): void =>
      list()!.querySelector<HTMLElement>('.action button')!.click();
    expand();
    await waitUntil(() => list()?.querySelector('sl-switch'));
    const root = list()!;
    expect(root.querySelector('sl-copy-button')).to.have.property(
      'value',
      scoped
    );
    await toggle(root);
    const url = scoped + '/discovery';
    await waitUntil(() => root.querySelector('code')?.textContent === url);
    expect(root.querySelector('span[title="' + url + '"]')).to.exist;
    expect(await copied(root, 'Copy endpoint')).to.equal(url);
    [...root.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.includes('Connect an agent'))!
      .click();
    await waitUntil(() => host.querySelector('mcp-setup-dialog'));
    const dialog = host.querySelector('mcp-setup-dialog')!;
    expect(await copied(dialog.shadowRoot!, 'Copy discovery URL')).to.equal(
      url
    );
    const wizard = await custom(dialog.shadowRoot!);
    await waitUntil(() =>
      wizard.querySelector('section.notice')?.textContent?.includes(url)
    );
    dialog.dispatchEvent(new Event('close'));
    await waitUntil(() => !host.querySelector('mcp-setup-dialog'));
    expand();
    await waitUntil(() => !root.querySelector('sl-switch'));
    expand();
    await waitUntil(() => root.querySelector('sl-switch'));
    expect(await copied(root, 'Copy endpoint')).to.equal(scoped);
  });

  it('preserves the reviewed Add receipt path and drops the option on a changed binding', async () => {
    permissions.push('manage_tools');
    const host = await fixture(
      html`<add-agent .session=${session}></add-agent>`
    );
    const receipt = {
      operation_id: 'operation',
      credential_id: 'binding',
      state: 'verified',
      endpoint: '/mcp/v1/sets/docs',
    };
    Object.assign(host, { step: 3, receipt });
    const root = host.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-endpoint]'));
    expect(root.querySelector('[data-endpoint]')?.textContent).to.equal(scoped);
    await toggle(root);
    root.querySelector<HTMLElement>('[data-copy=endpoint]')!.click();
    expect(clipboard.lastCall.args[0]).to.equal(scoped + '/discovery');
    Object.assign(host, {
      receipt: { ...receipt, credential_id: 'replacement' },
    });
    await waitUntil(
      () => root.querySelector('[data-endpoint]')?.textContent === scoped
    );
    Object.assign(host, { receipt: { ...receipt, state: 'changed' } });
    await waitUntil(() => !root.querySelector('sl-switch'));
    expect(root.querySelector('[data-copy=endpoint]')).to.be.null;
  });

  async function guided(): Promise<ShadowRoot> {
    permissions.push('view_mcp_servers');
    const page = await fixture(
      html`<connection-setup-page
        .session=${session}
        address="/console/tools?setup=mcp&setup_service=service"
      ></connection-setup-page>`
    );
    const host = () => page.shadowRoot!.querySelector('mcp-connection-setup');
    await waitUntil(() => host()?.shadowRoot?.querySelector('ol'));
    return host()!.shadowRoot!;
  }

  for (const change of ['denied', 'replacement', 'changed viewer']) {
    it(
      'preserves a verified guided choice and blocks ' + change + ' on refresh',
      async () => {
        await setViewport({ width: 390, height: 844 });
        const root = await guided();
        const select = 'select:has(option[value="docs"])';
        const refresh = (): void =>
          [...root.querySelectorAll('sl-button')]
            .find((b) => b.textContent?.includes('Refresh setup status'))!
            .click();
        await waitUntil(() => root.querySelector(select));
        edit(root, select, 'docs');
        await waitUntil(() => root.querySelector('sl-copy-button'));
        const before = api.callsTo('/api/v1/tool-sets/mine').length;
        refresh();
        await waitUntil(
          () =>
            api.callsTo('/api/v1/tool-sets/mine').length > before &&
            root.querySelector('sl-copy-button')
        );
        expect(root.querySelector('pre')?.textContent).to.equal(scoped);
        if (change === 'denied') {
          for (const path of ['/api/v1/tool-sets', '/api/v1/tool-sets/mine'])
            api.stub
              .withArgs(path)
              .callsFake(async () => Response.json({}, { status: 403 }));
        } else if (change === 'replacement') {
          api.stub
            .withArgs('/api/v1/tool-sets')
            .callsFake(async () =>
              Response.json([{ ...docs, id: 'replacement' }])
            );
        } else account = 'different';
        refresh();
        await waitUntil(
          () =>
            !root.host.isConnected ||
            root.textContent?.includes('unavailable') ||
            root.textContent?.includes('Could not verify')
        );
        if (root.host.isConnected)
          expect(
            root.querySelector(
              'pre,sl-copy-button,[data-managed],preloop-deploy-wizard'
            )
          ).to.be.null;
      }
    );
  }

  it('carries the scoped URL through guided setup, all copy controls and the managed handoff', async () => {
    const root = await guided();
    const select = 'select:has(option[value="docs"])';
    await waitUntil(() => root.querySelector(select));
    expect(root.querySelector('sl-switch')).to.be.null;
    edit(root, select, 'docs');
    await waitUntil(() => root.querySelector('sl-switch'));
    await toggle(root);
    const url = scoped + '/discovery';
    for (const id of clients) {
      edit(root, 'select:has(option[value=cursor])', id);
      await (root.host as LitElement).updateComplete;
      expect(root.querySelector('pre')?.textContent).to.equal(url);
      const code = root.querySelector<HTMLInputElement>(
        '[copy-label="Copy client configuration"]'
      )!.value;
      checkCommand(id, code, url);
      if (code !== url)
        expect(
          root.querySelector('[copy-label="Copy endpoint"]')
        ).to.have.property('value', url);
      expect(root.textContent)
        .to.include('search_tools')
        .and.include('call_tool');
    }
    expect(await copied(root, 'Copy client configuration')).to.equal(url);
    root.querySelector<HTMLElement>('[data-managed]')!.click();
    const wizard = () =>
      root.querySelector('preloop-deploy-wizard')?.shadowRoot;
    await waitUntil(() =>
      wizard()?.querySelector('section.notice')?.textContent?.includes(url)
    );
    wizard()!.querySelector<HTMLElement>('.wizard-back')!.click();
    await waitUntil(() => !wizard());
    edit(root, select, '');
    await waitUntil(() => !root.querySelector('sl-switch'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
    edit(root, select, 'docs');
    await waitUntil(() => root.querySelector('sl-switch'));
    expect(root.querySelector('sl-switch')).to.have.property('checked', false);
    Object.assign(root.host, { inventoryReady: false });
    await waitUntil(() => !root.querySelector('sl-switch'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
  });

  it('keeps member setup under every assigned limit and blocks lost access before a new account renders', async () => {
    permissions.splice(0, 2);
    api.stub
      .withArgs('/api/v1/tool-sets')
      .callsFake(async () => Response.json({}, { status: 403 }));
    api.stub.withArgs('/api/v1/tool-sets/mine').callsFake(async () =>
      Response.json({
        can_manage: false,
        assignments: [{ ...docs, source: 'team', label: 'Team' }],
      })
    );
    const root = await guided();
    await waitUntil(() => root.querySelector('sl-switch'));
    await toggle(root);
    expect(await copied(root, 'Copy client configuration')).to.equal(
      scoped + '/discovery'
    );
    expect(root.querySelector('[data-managed]')).to.be.null;
    Object.assign(root.host, {
      memberAccess: {
        can_manage: false,
        assignments: [{ ...docs, enabled: false }],
      },
    });
    await waitUntil(() => !root.querySelector('sl-switch'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
    Object.assign(root.host, { memberAccess: null });
    await waitUntil(() => root.textContent?.includes('access is unavailable'));
    expect(root.querySelector('sl-copy-button')).to.be.null;
    session.cache.dispose();
    await waitUntil(() => !root.host.isConnected || !root.querySelector('ol'));
  });

  for (const state of ['disconnected', null, undefined] as const) {
    it(`blocks client discovery with personal status ${state}`, async () => {
      api.stub.withArgs('/api/v1/mcp-servers').callsFake(async () =>
        Response.json([
          {
            id: 'service',
            name: 'Service',
            status: 'active',
            connection_mode: 'per_member',
            auth_type: 'oauth',
            connection_state: 'connected',
            member_connection_state: state,
          },
        ])
      );
      const root = await guided();
      await waitUntil(() => root.querySelector('option[value=docs]'));
      edit(root, 'select:has(option[value=docs])', 'docs');
      const message =
        state === 'disconnected'
          ? 'Authorize your own provider sign-in first'
          : 'Your connection status is unavailable';
      await waitUntil(() => root.textContent?.includes(message));
      expect(root.querySelector('sl-copy-button,sl-switch,[data-managed]')).to
        .be.null;
      expect(api.callsTo(/upstream-connections/).length).to.equal(
        state === undefined ? 1 : 0
      );
    });
  }

  it('keeps the original scoped configuration when the New setup page is inactive', async () => {
    session.enabled = false;
    setNewConsoleForTest(false);
    const root = await guided();
    await waitUntil(() => root.querySelector('option[value=docs]'));
    edit(root, 'select:has(option[value=docs])', 'docs');
    await waitUntil(() => root.querySelector('sl-copy-button'));
    expect(root.querySelector('sl-switch,[data-managed]')).to.be.null;
    expect(await copied(root, 'Copy client configuration')).to.equal(scoped);
  });

  it('matches Find phrases only on the eligible existing action', () => {
    const find = (): readonly string[] => {
      const access = {
        can: (wanted: string[]) => wanted.some((p) => permissions.includes(p)),
        feature: () => false,
        capability: () => false,
        fleetAllowed: false,
        superuser: false,
        ciSetup: false,
      };
      const action = addActionsFor(access, navigationTree(access), []).find(
        (row) => row.id === 'agent.connect'
      )!;
      expect(action.href).to.equal(
        '/console/agents/connections?dialog=connect'
      );
      return action.phrases;
    };
    expect(find())
      .to.include('tool discovery')
      .and.include('set up a managed agent');
    permissions.splice(0, 1);
    expect(find()).not.to.include('register an agent');
  });

  it('refuses another member’s setup without exposing their endpoint', async () => {
    api.stub.withArgs(sinon.match(/connections\/setup/)).callsFake(async () =>
      Response.json({
        member: 'other',
        sets: [],
        bound: null,
        slug: null,
        servers: [],
      })
    );
    const host = await fixture(
      html`<connect-agent .session=${session}></connect-agent>`
    );
    await waitUntil(() => host.shadowRoot?.querySelector('[role=alert]'));
    expect(
      host.shadowRoot!.querySelector('sl-switch,[data-managed],sl-copy-button')
    ).to.be.null;
    expect(
      host.shadowRoot!.querySelector('footer [variant=primary]')
    ).to.have.property('disabled', true);
  });

  it('allows self-only setup without reading the server catalogue or assigning a set', async () => {
    permissions.splice(1, 1);
    const root = await custom(await dialog());
    await waitUntil(() => root.querySelector('[name=usage]'));
    expect(root.querySelector('[label=Owner],[data-create-set]')).to.be.null;
    expect(root.querySelector('section.notice')?.textContent).to.include(
      'No direct tool set'
    );
    expect(api.callsTo(/tool-sets|mcp-servers|tools\/summary/)).to.be.empty;
  });

  it('retries optional inline catalogue reads with the draft and scope intact', async () => {
    const root = await custom(await dialog());
    await waitUntil(() => root.querySelector('[data-create-set]'));
    edit(root, '[name=display_name]', 'Reader');
    const create =
      root.querySelector<HTMLElementTagNameMap['sl-button']>(
        '[data-create-set]'
      )!;
    // The choices load first, and the wizard ignores a click until they have.
    await waitUntil(() => !create.disabled && !create.loading);
    const servers = api.stub.withArgs('/api/v1/mcp-servers');
    servers.onFirstCall().resolves(Response.json({}, { status: 403 }));
    servers.onSecondCall().resolves(Response.json([]));
    create.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('tool-sets-panel')).to.be.null;
    create.click();
    await waitUntil(() => root.querySelector('tool-sets-panel'));
    root
      .querySelector('tool-sets-panel')!
      .dispatchEvent(new Event('tool-set-cancel'));
    await waitUntil(() => !root.querySelector('tool-sets-panel'));
    expect(root.querySelector('[name=display_name]')).to.have.property(
      'value',
      'Reader'
    );
    expect(root.querySelector(selected)).to.have.property('value', '');
  });

  it('reviews an unknown tool count before acknowledgement without loading server details', async () => {
    const summaryStatus = sinon.promise<number>();
    const summary = api.stub
      .withArgs('/api/v1/tools/summary')
      .callsFake(async () =>
        Response.json({}, { status: await summaryStatus })
      );
    const root = await custom(await dialog('docs'));
    await waitUntil(() => summary.called);
    await (root.host as LitElement).updateComplete;
    expect(root.querySelector('[data-empty-set]')).to.be.null;
    await summaryStatus.resolve(403);
    await waitUntil(() => root.querySelector('[data-empty-set]'));
    expect(api.callsTo('/api/v1/mcp-servers')).to.be.empty;
    const review = root.querySelector('section.notice')!;
    const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
    expect(
      review.compareDocumentPosition(ack) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.ok;
    expect(review.textContent).to.include('Documents').and.include(scoped);
    expect(ack.textContent).to.include('unavailable');
    edit(root, '[name=display_name]', 'Reader');
    await (root.host as LitElement).updateComplete;
    expect(root.querySelector(registration)).to.have.property('disabled', true);
    ack.checked = true;
    ack.dispatchEvent(new Event('sl-change'));
    await waitUntil(
      () =>
        root.querySelector<HTMLButtonElement>(registration)?.disabled === false
    );
    edit(root, selected, '');
    await waitUntil(() => !root.querySelector('[data-empty-set]'));
    edit(root, selected, docs.id);
    await waitUntil(() => root.querySelector('[data-empty-set]'));
    expect(root.querySelector('[data-empty-set]')).to.have.property(
      'checked',
      false
    );
  });

  describe('MCP first use from Connect an agent', () => {
    const agent = {
      id: 'example-agent',
      owner_user_id: 'self',
      lifecycle_state: 'active',
      is_shared: false,
    };
    const credential = {
      id: 'issued',
      api_key_id: 'backing-key',
      last_issued_at: '2026-01-01T10:00:00Z',
      created_by_user_id: 'self',
      status: 'active',
    };
    const credentials = '/api/v1/agents/' + agent.id + '/credentials';
    const pending = {
      agent_id: agent.id,
      owner_user_id: agent.owner_user_id,
      credential_id: credential.id,
      api_key_id: credential.api_key_id,
      last_issued_at: credential.last_issued_at,
      model_succeeded: false,
      mcp_succeeded: false,
    };
    const success = { ...pending, mcp_succeeded: true };
    let root: ShadowRoot;
    let mint: sinon.SinonStub;
    let checks: sinon.SinonStub;
    let clock: sinon.SinonFakeTimers;

    // A native body is read outside the fake clock and can finish after the
    // checks below. These bodies are ready at once, so a tick covers the read.
    function reply(body: unknown, status = 200): Response {
      const response = new Response(null, { status });
      response.json = async () => structuredClone(body);
      response.clone = () => reply(body, status);
      return response;
    }

    beforeEach(async () => {
      permissions.push('view_agents');
      const post = sinon.match({ method: 'POST' });
      const register = api.stub.withArgs('/api/v1/agents', post);
      register.resolves(Response.json(agent, { status: 201 }));
      mint = api.stub.withArgs(credentials, post);
      mint.resolves(
        Response.json({ credential, token: '[hidden]' }, { status: 201 })
      );
      checks = api.stub.withArgs(
        credentials + '/' + credential.id + '/first-use'
      );

      const setup = await dialog('docs');
      await toggle(setup);
      root = await custom(setup);
      await waitUntil(
        () => root.querySelector<HTMLInputElement>(selected)?.value === docs.id
      );
      edit(root, '[name=display_name]', 'Reader');
      const submit = root.querySelector<HTMLButtonElement>(registration)!;
      await waitUntil(() => !submit.disabled);
      const registered = oneEvent(root.host, 'deploy-custom-agent-success');
      clock = sinon.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      submit.click();
      await registered;
      await (root.host as LitElement).updateComplete;
      expect(JSON.parse(register.firstCall.args[1].body)).to.deep.equal({
        display_name: 'Reader',
        tool_set_id: docs.id,
      });
      expect(JSON.parse(mint.firstCall.args[1].body).scopes).to.deep.equal([
        'mcp:read',
        'mcp:write',
      ]);
      expect(root.textContent).to.include(scoped + '/discovery');
      expect(root.textContent).to.include(
        'Searching alone does not verify a call'
      );
      expect(root.querySelectorAll('[data-key]')).to.have.length(2);
    });

    afterEach(() => {
      clock?.restore();
      expect(mint.callCount).to.equal(1);
      expect(api.callsTo(credentials, 'GET')).to.be.empty;
      for (const call of checks.getCalls()) {
        expect(call.args[1].method ?? 'GET').to.equal('GET');
        expect(call.args[1].cache).to.equal('no-store');
      }
    });

    async function poll(count: number): Promise<void> {
      await clock.tickAsync(2500);
      await new Promise(requestAnimationFrame);
      expect(checks.callCount).to.equal(count);
    }

    it('waits for the issued credential’s successful MCP call', async () => {
      // Search and refused calls leave both success flags false.
      checks.onFirstCall().resolves(reply(pending));
      checks
        .onSecondCall()
        .resolves(reply({ ...pending, model_succeeded: true }));
      checks
        .onThirdCall()
        .resolves(reply({ ...success, model_succeeded: true }));
      for (const count of [1, 2]) {
        await poll(count);
        expect(root.querySelector('.check-status')?.textContent).to.include(
          'Last checked'
        );
        expect(root.querySelector('.conn-waiting sl-spinner')).to.exist;
        expect(root.querySelector('.conn-connected')).to.be.null;
        expect(root.querySelectorAll('[data-key]')).to.have.length(2);
      }
      await poll(3);
      expect(root.querySelector('.conn-connected')?.textContent).to.include(
        'MCP tool call succeeded'
      );
      expect(root.querySelector('[data-key]')).to.be.null;
      await poll(3);
    });

    it('retries a transient network failure without issuing another key', async () => {
      checks.onFirstCall().rejects(new TypeError('Failed to fetch'));
      checks.onSecondCall().resolves(reply(success));
      await poll(1);
      expect(root.querySelector('.check-status')?.textContent).to.include(
        'Could not check the connection'
      );
      expect(root.querySelector('[data-key]')).to.exist;
      await poll(2);
      expect(root.querySelector('.conn-connected')?.textContent).to.include(
        'MCP tool call succeeded'
      );
      expect(root.querySelector('[data-key]')).to.be.null;
    });

    it('keeps the key and manual completion when the server lacks the check', async () => {
      checks.resolves(reply(null, 404));
      await poll(1);
      expect(root.textContent).to.include('First use could not be verified');
      expect(root.querySelector('[data-key]')).to.exist;
      expect(root.querySelector('[data-retry]')).to.exist;
      expect(root.querySelector(registration)?.textContent).to.include('Done');
      expect(root.querySelector('.conn-connected')).to.be.null;
      await poll(1);
    });

    for (const reason of [
      'permission denial',
      'another credential’s success',
    ]) {
      it('retires setup and stops polling on ' + reason, async () => {
        checks.resolves(
          reason === 'permission denial'
            ? reply({}, 403)
            : reply({ ...success, credential_id: 'other' })
        );
        await poll(1);
        expect(root.textContent).to.include('Setup unavailable');
        expect(
          root.querySelector(
            '[data-key], [data-retry], .conn-connected, .conn-waiting'
          )
        ).to.be.null;
        await poll(1);
      });
    }
  });

  it('uses the confirmed saved scope only and withholds disabled row setup', async () => {
    docs.enabled = false;
    const host = await fixture(
      html`<tool-set-directory .session=${session}></tool-set-directory>`
    );
    const root = host.shadowRoot!;
    const list = () => root.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('.action button'));
    list()!.querySelector<HTMLElement>('.action button')!.click();
    await waitUntil(() => list()?.querySelector('.details sl-button'));
    expect(list()!.querySelector('sl-switch,sl-copy-button')).to.be.null;
    const connect = [...list()!.querySelectorAll('sl-button')].find((b) =>
      b.textContent?.includes('Connect an agent')
    )!;
    connect.click();
    await (host as LitElement).updateComplete;
    expect(root.querySelector('mcp-setup-dialog')).to.be.null;
    Object.assign(host, {
      stage: 'saved',
      draft: { ...docs, slug: 'old' },
      selected: { ...docs, enabled: true },
    });
    await waitUntil(() => root.querySelector('sl-switch'));
    await toggle(root);
    expect(await copied(root, 'Copy endpoint')).to.equal(scoped + '/discovery');
    session.cache.dispose();
    await waitUntil(() => !root.querySelector('sl-switch'));
  });

  it('limits the managed receipt to the chosen usage and copies only its scoped address', async () => {
    const root = await custom(await dialog('docs'));
    await waitUntil(
      () => root.querySelector<HTMLInputElement>(selected)?.value === docs.id
    );
    // Render an inert receipt without registering, polling or issuing a key.
    Object.assign(root.host, {
      customSubStep: 'result',
      customCredentialToken: '[hidden]',
    });
    await waitUntil(() => root.querySelector('sl-switch'));
    expect(root.querySelector('.command-code')?.textContent).to.equal(scoped);
    expect(root.querySelector('.command-snippet')).to.be.null;
    await toggle(root);
    const url = scoped + '/discovery';
    expect(root.querySelector('.command-code')?.textContent).to.equal(url);
    const copy = root.querySelector('sl-copy-button:not([data-key])')!;
    copy.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => clipboard.calledOnce);
    expect(clipboard.lastCall.args[0]).to.equal(url);
    expect(root.textContent)
      .to.include('search_tools')
      .and.include('call_tool');
    Object.assign(root.host, { customUsage: 'both' });
    await waitUntil(() => root.querySelector('.command-snippet'));
    expect(root.querySelector('sl-switch')).to.have.property('checked', false);
    await toggle(root);
    expect(root.textContent)
      .to.include('search_tools')
      .and.include('call_tool');
    Object.assign(root.host, { customUsage: 'models' });
    await waitUntil(() => !root.querySelector('sl-switch'));
    expect(root.textContent)
      .not.to.include('/mcp/v1')
      .and.not.to.include('Authorization header');
    expect(root.querySelector('.command-snippet')).to.exist;
    expect(root.textContent).not.to.include('Searching alone');
  });

  it('uses the requested discovery endpoint in supported key command strings', () => {
    for (const url of [baseUrl + '/discovery', scoped + '/discovery']) {
      for (const client of [
        'Cursor',
        'Claude Code',
        'Codex CLI',
        'Gemini CLI',
        'VS Code',
      ] as const) {
        const command = mcpSetupCommand(
          client,
          '[hidden]',
          location.origin,
          url
        );
        if (client === 'Cursor') {
          const config = atob(
            decodeURIComponent(command.match(/config=([^']+)/)![1])
          );
          expect(JSON.parse(config).url).to.equal(url);
        } else if (client === 'VS Code') {
          expect(JSON.parse(command.match(/\{.*\}/)![0]).url).to.equal(url);
        } else expect(command).to.include(url);
        if (client === 'Codex CLI')
          expect(command).to.include('--bearer-token-env-var PRELOOP_MCP_KEY');
      }
    }
  });

  // Capture the serialized request at fetch and stop before creating anything.
  function registrationBodies(): unknown[] {
    const bodies: unknown[] = [];
    api.stub.withArgs('/api/v1/agents').callsFake(async (_, init) => {
      bodies.push(JSON.parse(init.body));
      return Response.json({ detail: 'Stopped for review' }, { status: 400 });
    });
    return bodies;
  }

  for (const enabled of [false, true]) {
    describe(
      enabled ? 'New scoped registration' : 'Classic scoped registration',
      () => {
        beforeEach(() => {
          session.enabled = enabled;
          setNewConsoleForTest(enabled);
        });

        for (const reason of ['missing', 'disabled', 'self only', 'denied']) {
          it('withholds the scoped action when ' + reason, async () => {
            if (reason === 'missing') available = false;
            if (reason === 'disabled') docs.enabled = false;
            if (reason === 'self only') permissions.splice(1, 1);
            if (reason === 'denied') permissions.splice(0, 1);
            const root = await custom(await dialog('docs'));
            // The form shows a disabled action until the choices have loaded.
            await waitUntil(() => root.querySelector('[role=alert]'));
            expect(root.querySelector(registration)).to.be.null;
            expect(root.querySelector('[data-empty-set]')).to.be.null;
          });
        }

        it('removes personal commands when a scoped endpoint changes while open', async () => {
          const root = await dialog('docs');
          await toggle(root);
          expect(root.querySelector('pre')?.textContent).to.include(scoped);
          Object.assign(root.host, { setSlug: '', setId: '' });
          await (root.host as LitElement).updateComplete;
          expect(root.querySelector('[role=alert]')).to.exist;
          expect(root.querySelector('pre, sl-switch, sl-copy-button')).to.be
            .null;
          Object.assign(root.host, { open: false });
          await (root.host as LitElement).updateComplete;
          Object.assign(root.host, { open: true });
          await (root.host as LitElement).updateComplete;
          expect(root.querySelector('pre')?.textContent)
            .to.include(baseUrl)
            .and.not.include('/discovery');
        });

        it('keeps an inherited URL separate from direct managed assignment', async () => {
          const bodies = registrationBodies();
          const host = await fixture(
            html`<mcp-setup-dialog
              open
              .inheritedSlug=${docs.slug}
              .assignedSets=${[docs.name]}
            ></mcp-setup-dialog>`
          );
          const link = host.shadowRoot!;
          expect(link.querySelector('pre')?.textContent).to.include(scoped);
          const root = await custom(link);
          await waitUntil(() => root.querySelector('sl-option[value=owner]'));
          expect(root.querySelector(selected)).to.have.property('value', '');
          expect(root.querySelector('section.notice')?.textContent)
            .to.include('No direct tool set')
            .and.not.include(scoped);
          edit(root, '[name=display_name]', 'Reader');
          const submit = root.querySelector<HTMLButtonElement>(registration)!;
          await waitUntil(() => !submit.disabled);
          submit.click();
          await waitUntil(() => bodies.length > 0);
          expect(bodies).to.deep.equal([{ display_name: 'Reader' }]);
        });

        it('refuses a different set that reuses the incoming slug', async () => {
          api.stub
            .withArgs('/api/v1/tool-sets')
            .callsFake(async () =>
              Response.json([{ ...docs, id: 'replacement' }])
            );
          const root = await custom(await dialog('docs'));
          await waitUntil(() => root.querySelector('[role=alert]'));
          expect(root.querySelector(registration)).to.be.null;
        });

        it('retains the selected restriction when switching to models and blocks a stale set', async () => {
          const bodies = registrationBodies();
          const root = await custom(await dialog('docs'));
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          edit(root, '[name=usage]', 'models');
          const wizard = root.host as LitElement;
          await wizard.updateComplete;
          expect(root.querySelector(selected)).to.have.property(
            'value',
            docs.id
          );
          // The selected set can appear while its tool summary is still loading.
          const next =
            root.querySelector<HTMLElementTagNameMap['sl-button']>(
              registration
            )!;
          await waitUntil(() => !next.disabled, 'Continue enabled');
          await next.updateComplete;
          next.click();
          await wizard.updateComplete;
          expect(root.querySelector('.wizard-summary')).to.exist;
          expect(root.querySelector('section.notice')?.textContent)
            .to.include(docs.name)
            .and.not.include('/mcp/');
          docs.enabled = false;
          root.querySelector<HTMLElement>(registration)!.click();
          await waitUntil(
            () => bodies.length || root.querySelector('[role=alert]')
          );
          expect(bodies).to.be.empty;
        });

        it('does not silently drop a cleared set or reuse a changed link on submit', async () => {
          const bodies = registrationBodies();
          const link = await dialog('docs');
          const root = await custom(link);
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          edit(root, selected, '');
          await (root.host as LitElement).updateComplete;
          expect(root.querySelector(registration)).to.have.property(
            'disabled',
            true
          );
          expect(root.textContent).not.to.include('No direct tool set');
          edit(root, selected, docs.id);
          await waitUntil(
            () => !root.querySelector<HTMLButtonElement>(registration)?.disabled
          );
          const submit = root.querySelector<HTMLElement>(registration)!;
          Object.assign(link.host, { setSlug: '' });
          await (link.host as LitElement).updateComplete;
          submit.click();
          await (root.host as LitElement).updateComplete;
          expect(bodies).to.be.empty;
          expect(
            link.querySelector('[role=alert]') ||
              root.querySelector('[role=alert]')
          ).to.exist;
        });

        it('rechecks the selected set at the model step before making a request', async () => {
          const bodies = registrationBodies();
          const root = await custom(await dialog('docs'));
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          edit(root, '[name=usage]', 'both');
          await (root.host as LitElement).updateComplete;
          const next = root.querySelector<HTMLButtonElement>(registration)!;
          await waitUntil(() => !next.disabled);
          next.click();
          await waitUntil(() => root.querySelector('.wizard-summary'));
          Object.assign(root.host, {
            customSets: [{ ...docs, slug: 'changed' }],
          });
          root.querySelector<HTMLElement>(registration)!.click();
          await (root.host as LitElement).updateComplete;
          expect(bodies).to.be.empty;
          expect(root.querySelector('[role=alert]')).to.exist;
        });

        for (const reason of [
          'disabled',
          'renamed',
          'missing',
          'members changed',
          'rules changed',
          'permission lost',
        ]) {
          it('refuses a set that changed after review: ' + reason, async () => {
            const bodies = registrationBodies();
            const root = await custom(await dialog('docs'));
            await waitUntil(
              () =>
                root.querySelector<HTMLInputElement>(selected)?.value ===
                docs.id
            );
            edit(root, '[name=display_name]', 'Reader');
            const submit = root.querySelector<HTMLButtonElement>(registration)!;
            await waitUntil(() => !submit.disabled);
            if (reason === 'permission lost') permissions.splice(0, 1);
            api.stub
              .withArgs('/api/v1/tool-sets/selection/selection')
              .callsFake(async () =>
                reason === 'missing'
                  ? Response.json({}, { status: 404 })
                  : Response.json({
                      ...docs,
                      enabled: reason !== 'disabled',
                      members: reason === 'members changed' ? [] : docs.members,
                      rules:
                        reason === 'rules changed'
                          ? [{ ...docs.members[0], decision: 'deny' }]
                          : undefined,
                      slug: reason === 'renamed' ? 'changed' : docs.slug,
                    })
              );
            submit.click();
            await waitUntil(
              () => bodies.length > 0 || root.querySelector('[role=alert]')
            );
            expect(bodies).to.be.empty;
            expect(root.textContent).not.to.include('No direct tool set');
            expect(api.callsTo('/api/v1/mcp-servers')).to.be.empty;
          });
        }

        it('accepts identical members and rules in a different response order', async () => {
          const bodies = registrationBodies();
          const members = [
            ...docs.members,
            { mcp_server_id: 'service', tool_name: 'read_item' },
          ];
          const rules = members.map((member) => ({
            ...member,
            decision: 'require_approval',
          }));
          api.stub
            .withArgs('/api/v1/tool-sets')
            .callsFake(async () =>
              Response.json([{ ...docs, members, rules }])
            );
          api.stub
            .withArgs('/api/v1/tool-sets/selection/selection')
            .callsFake(async () =>
              Response.json({
                ...docs,
                members: [...members].reverse(),
                rules: [...rules].reverse(),
              })
            );
          const root = await custom(await dialog('docs'));
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          const submit = root.querySelector<HTMLButtonElement>(registration)!;
          await waitUntil(() => !submit.disabled);
          submit.click();
          await waitUntil(
            () => bodies.length > 0 || root.querySelector('[role=alert]')
          );
          expect(bodies).to.deep.equal([
            { display_name: 'Reader', tool_set_id: docs.id },
          ]);
        });

        it('ignores a pending selection read after losing the session', async () => {
          const bodies = registrationBodies();
          const root = await custom(await dialog('docs'));
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          const submit = root.querySelector<HTMLButtonElement>(registration)!;
          await waitUntil(() => !submit.disabled);
          let finish!: (response: Response) => void;
          const read = api.stub.withArgs(
            '/api/v1/tool-sets/selection/selection'
          );
          read.callsFake(
            () =>
              new Promise<Response>((resolve) => {
                finish = resolve;
              })
          );
          submit.click();
          await waitUntil(() => read.calledOnce);
          expect(read.firstCall.args[1].cache).to.equal('no-store');
          session.cache.dispose();
          finish(Response.json(docs));
          await new Promise(requestAnimationFrame);
          expect(bodies).to.be.empty;
          expect(root.querySelector(registration)).to.be.null;
        });

        it('drops the acknowledged count on owner change and blocks revoked access', async () => {
          const bodies = registrationBodies();
          api.stub
            .withArgs('/api/v1/tools/summary')
            .callsFake(async () => Response.json({}, { status: 403 }));
          const root = await custom(await dialog('docs'));
          await waitUntil(() => root.querySelector('[data-empty-set]'));
          edit(root, '[name=display_name]', 'Reader');
          const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
          const submit = root.querySelector<HTMLButtonElement>(registration)!;
          ack.checked = true;
          ack.dispatchEvent(new Event('sl-change'));
          await waitUntil(() => !submit.disabled);
          edit(root, '[label=Owner]', 'owner');
          await (root.host as LitElement).updateComplete;
          expect(ack.checked).to.be.false;
          expect(submit.disabled).to.be.true;
          expect(root.querySelector('section.notice')?.textContent)
            .to.include('Team member')
            .and.include(scoped);
          ack.checked = true;
          ack.dispatchEvent(new Event('sl-change'));
          await waitUntil(() => !submit.disabled);
          session.cache.dispose();
          submit.click();
          await (root.host as LitElement).updateComplete;
          expect(root.querySelector(registration)).to.be.null;
          expect(bodies).to.be.empty;
          expect(api.callsTo('/api/v1/mcp-servers')).to.be.empty;
        });
      }
    );
  }

  it('shows assignments on a managed result only for the confirmed active agent', async () => {
    const root = await custom(await dialog());
    await waitUntil(() => root.querySelector('sl-option[value=owner]'));
    const host = root.host as LitElement;
    Object.assign(host, {
      customAgentId: 'agent',
      customSubStep: 'result',
      customOwner: 'owner',
    });
    await host.updateComplete;
    expect(root.querySelector('upstream-connections')).to.be.null;
    Object.assign(host, { customAssignmentOwner: 'current-owner' });
    host.requestUpdate();
    await host.updateComplete;
    const panel = root.querySelector('upstream-connections');
    expect(panel).to.have.property('principalId', 'agent');
    expect(panel).to.have.property('ownerId', 'current-owner');
    expect(root.querySelector('[data-key]')).to.be.null;
    expect(api.calls.every((call) => call.method === 'GET')).to.be.true;
  });

  it('rechecks the selected owner without joining an earlier caller read', async () => {
    const bodies = registrationBodies();
    const root = await custom(await dialog('docs'));
    await waitUntil(
      () => root.querySelector<HTMLInputElement>(selected)?.value === docs.id
    );
    edit(root, '[name=display_name]', 'Reader');
    edit(root, '[label=Owner]', 'owner');
    const submit = root.querySelector<HTMLButtonElement>(registration)!;
    await waitUntil(() => !submit.disabled);
    const recheck = api.stub.withArgs('/api/v1/tool-sets/callers');
    recheck.callsFake(async () => Response.json([]));
    submit.click();
    await waitUntil(() =>
      root.textContent?.includes('Could not confirm the selected owner')
    );
    expect(recheck.lastCall.args[1].cache).to.equal('no-store');
    expect(bodies).to.be.empty;
  });

  it('keeps ordinary Classic registration independent of the optional catalogue', async () => {
    setConsoleSession(null);
    setNewConsoleForTest(false);
    permissions.splice(1, 1);
    const bodies = registrationBodies();
    const root = await custom(await dialog());
    edit(root, '[name=display_name]', 'Reader');
    const submit = root.querySelector<HTMLButtonElement>(registration)!;
    await waitUntil(() => !submit.disabled);
    expect(root.querySelector('[label=Owner]')).to.be.null;
    expect(root.querySelector('section.notice')?.textContent)
      .to.include('No direct tool set')
      .and.include(baseUrl);
    submit.click();
    await waitUntil(() => bodies.length === 1);
    expect(bodies).to.deep.equal([{ display_name: 'Reader' }]);
    expect(api.callsTo(/tool-sets|mcp-servers|tools\/summary/)).to.be.empty;
  });

  for (const enabled of [false, true]) {
    for (const usage of ['mcp', 'models', 'both']) {
      it(
        'matches the ' +
          (enabled ? 'New' : 'Classic') +
          ' review and request for ' +
          usage,
        async () => {
          session.enabled = enabled;
          setNewConsoleForTest(enabled);
          const bodies = registrationBodies();
          if (usage === 'mcp')
            api.stub
              .withArgs('/api/v1/tools/summary')
              .callsFake(async () => Response.json({}, { status: 403 }));
          const root = await custom(await dialog('docs'));
          await waitUntil(
            () =>
              root.querySelector<HTMLInputElement>(selected)?.value === docs.id
          );
          edit(root, '[name=display_name]', 'Reader');
          edit(root, '[label=Owner]', 'owner');
          edit(root, '[name=usage]', usage);
          const wizard = root.host as LitElement;
          await wizard.updateComplete;
          if (usage === 'mcp') {
            await waitUntil(() => root.querySelector('[data-empty-set]'));
            const ack =
              root.querySelector<HTMLInputElement>('[data-empty-set]')!;
            expect(ack.textContent).to.include('unavailable');
            ack.checked = true;
            ack.dispatchEvent(new Event('sl-change'));
            await (root.host as LitElement).updateComplete;
          } else {
            const next =
              root.querySelector<HTMLElementTagNameMap['sl-button']>(
                registration
              )!;
            await waitUntil(() => !next.disabled, 'Continue enabled');
            await next.updateComplete;
            next.click();
            await wizard.updateComplete;
            expect(root.querySelector('.wizard-summary')).to.exist;
          }
          const review =
            root.querySelector('section.notice')?.textContent ?? '';
          expect(review).to.include('Team member');
          if (usage === 'models') {
            expect(review).to.include('Documents').and.not.include('/mcp/');
          } else {
            expect(review).to.include('Documents').and.include(scoped);
          }
          root.querySelector<HTMLElement>(registration)!.click();
          await waitUntil(() =>
            root.textContent?.includes('Stopped for review')
          );
          expect(bodies).to.deep.equal([
            {
              display_name: 'Reader',
              owner_user_id: 'owner',
              tool_set_id: docs.id,
            },
          ]);
        }
      );
    }
  }

  it('keeps Classic custom setup and Back separate from personal client commands', async () => {
    session.enabled = false;
    setNewConsoleForTest(false);
    const root = await dialog('docs');
    const wizard = await custom(root);
    await waitUntil(
      () => wizard.querySelector<HTMLInputElement>(selected)?.value === docs.id
    );
    expect(wizard.querySelector('[name="usage"]')).to.have.property(
      'value',
      'mcp'
    );
    expect(wizard.textContent).to.include('Step 1 of 2');
    expect(wizard.textContent).to.include('What this allows');
    wizard.querySelector<HTMLElement>('.wizard-back')!.click();
    await waitUntil(() => !root.querySelector('preloop-deploy-wizard'));
    expect(root.querySelector('pre')!.textContent).to.include(
      '/mcp/v1/sets/docs'
    );
  });

  it('refreshes only the selected Tool set and retires the client dialog when it disappears', async () => {
    await setViewport({ width: 390, height: 844 });
    api.stub.withArgs(path + '/setup?selection=selection').callsFake(async () =>
      Response.json({
        member: 'self',
        bound: null,
        slug: available ? 'docs' : null,
        sets: available ? [docs] : [],
        servers: [
          {
            id: 'one',
            name: 'Documents',
            mode: 'per_member',
            auth: 'oauth',
            state: 'reconnect_required',
          },
          {
            id: 'two',
            name: 'Shared',
            mode: 'shared',
            auth: 'oauth',
            state: 'connected',
          },
        ],
      })
    );
    const panel = await fixture(
      html`<tool-sets-panel .session=${session}></tool-sets-panel>`
    );
    const host =
      panel.shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    const list = () => host.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('.action button'));
    list()!.querySelector<HTMLElement>('.action button')!.click();
    await waitUntil(() => list()?.querySelector('.details sl-button'));
    [...list()!.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.includes('Connect an agent'))!
      .click();
    const dialog = () => host.querySelector('mcp-setup-dialog')?.shadowRoot;
    await waitUntil(() => dialog()?.querySelector('upstream-connections'));
    const panels = dialog()!.querySelectorAll('upstream-connections');
    expect(panels).to.have.length(1);
    expect(panels[0].shadowRoot?.textContent).to.include('Needs sign-in');
    expect(dialog()!.querySelector('[data-selection]')?.textContent).to.include(
      docs.name
    );
    expect(dialog()!.querySelector('pre')?.textContent).to.include(scoped);
    available = false;
    panels[0].dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail: [],
      })
    );
    await waitUntil(() =>
      host.textContent?.includes('Could not verify this tool set')
    );
    expect(dialog()).to.be.undefined;
  });

  it('reviews the exact set and owner from New Tools and only the active usage', async () => {
    const panel = await fixture(
      html`<tool-sets-panel .session=${session}></tool-sets-panel>`
    );
    const directory =
      panel.shadowRoot!.querySelector('tool-set-directory')!.shadowRoot!;
    const list = (): ShadowRoot | null | undefined =>
      directory.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => list()?.querySelector('.action button'));
    list()!.querySelector<HTMLElement>('.action button')!.click();
    await waitUntil(() => list()?.querySelector('.details sl-button'));
    [...list()!.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.includes('Connect an agent'))!
      .click();
    await waitUntil(() => directory.querySelector('mcp-setup-dialog'));
    const root = await custom(
      directory.querySelector('mcp-setup-dialog')!.shadowRoot!
    );
    await waitUntil(
      () => root.querySelector<HTMLInputElement>(selected)?.value === docs.id
    );
    edit(root, '[label="Owner"]', 'owner');
    edit(root, '[name="display_name"]', 'Reader');
    await waitUntil(
      () => !root.querySelector<HTMLButtonElement>(registration)?.disabled
    );
    const notice = (): string =>
      root.querySelector('section.notice')?.textContent ?? '';
    expect(notice())
      .to.include('What this allows')
      .and.include('Documents')
      .and.include('Team member');
    edit(root, '[name="usage"]', 'models');
    await (root.host as LitElement).updateComplete;
    expect(root.querySelector(selected)).to.have.property('value', docs.id);
    root.querySelector<HTMLElement>(registration)!.click();
    await waitUntil(() => root.querySelector('.wizard-summary'));
    expect(notice())
      .to.include('What this allows')
      .and.include('Documents')
      .and.not.include('/mcp/');
    root.querySelector<HTMLElement>('.wizard-back')!.click();
    await waitUntil(() => root.querySelector('[name="usage"]'));
    edit(root, '[name="usage"]', 'both');
    await waitUntil(() => root.querySelector(selected));
    root.querySelector<HTMLElement>(registration)!.click();
    await waitUntil(() => root.querySelector('.wizard-summary'));
    expect(notice()).to.include('Documents');
  });

  for (const reason of [
    'denied permission',
    'changed identity',
    'missing set',
    'disabled set',
  ]) {
    it(
      'blocks registration for ' +
        reason +
        ' without falling back to account access',
      async () => {
        if (reason === 'denied permission') permissions.splice(0, 1);
        if (reason === 'changed identity') account = 'elsewhere';
        if (reason === 'disabled set') docs.enabled = false;
        if (reason === 'missing set') available = false;
        const root = await custom(await dialog('docs'));
        await waitUntil(
          () =>
            root.querySelector('[role=alert]') ||
            root.querySelector('sl-option[value="owner"]')
        );
        expect(root.querySelector('[role=alert]')).to.exist;
        expect(root.querySelector(registration)).to.be.null;
        expect(root.querySelector('[data-create-set]')).to.be.null;
        if (!reason.endsWith('set'))
          expect(api.callsTo('/api/v1/tool-sets')).to.be.empty;
      }
    );
  }

  it('keeps personal and managed setup distinct and returns to the selected app and set', async () => {
    const host = await fixture<ConnectAgent>(
      html`<connect-agent .session=${session}></connect-agent>`
    );
    const root = host.shadowRoot!;
    await waitUntil(() => root.querySelector('option[value="selection"]'));
    edit(root, 'select:has(option[value="cursor"])', 'cursor');
    edit(root, 'select:has(option[value="selection"])', docs.id);
    await host.updateComplete;
    await waitUntil(
      () =>
        api.callsTo(path + '/setup').length === 2 &&
        !!root.querySelector('[data-managed]') &&
        !root.querySelector('sl-skeleton')
    );
    const action = root.querySelector<HTMLElement>('[data-managed]');
    expect(action).to.exist;
    action!.click();
    await waitUntil(
      () =>
        root
          .querySelector('preloop-deploy-wizard')
          ?.shadowRoot?.querySelector<HTMLInputElement>(selected)?.value ===
        docs.id
    );
    const wizard = root.querySelector('preloop-deploy-wizard')!.shadowRoot!;
    expect(root.querySelector('footer')).to.be.null;
    expect(wizard.querySelector('[name="usage"]')).to.have.property(
      'value',
      'mcp'
    );
    wizard.querySelector<HTMLElement>('.wizard-back')!.click();
    await waitUntil(() => root.querySelector('[data-managed]'));
    expect(
      root.querySelector('select:has(option[value="cursor"])')
    ).to.have.property('value', 'cursor');
    expect(
      root.querySelector('select:has(option[value="selection"])')
    ).to.have.property('value', docs.id);
    edit(root, 'select[data-auth]', 'key');
    await waitUntil(
      () => root.querySelector('option[value="cursor"]') === null
    );
    expect(root.querySelector('[data-managed]')).to.be.null;
  });

  it('offers no managed identity or existing key without agent permission', async () => {
    permissions.splice(0, 1);
    const host = await fixture<ConnectAgent>(
      html`<connect-agent .session=${session}></connect-agent>`
    );
    const root = host.shadowRoot!;
    await waitUntil(() => root.querySelector('option[value="selection"]'));
    expect(root.querySelector('[data-managed], option[value="key"]')).to.be
      .null;
  });

  it('keeps an inline set in one wizard, preserves the draft on cancel and forgets it on scope loss', async () => {
    const root = await custom(await dialog());
    await waitUntil(() => root.querySelector('sl-option[value="owner"]'));
    edit(root, '[name="display_name"]', 'Reader');
    edit(root, '[label="Owner"]', 'owner');
    const open = async (): Promise<ShadowRoot> => {
      root.querySelector<HTMLElement>('[data-create-set]')!.click();
      await waitUntil(() =>
        root.querySelector('tool-sets-panel')?.shadowRoot?.querySelector('form')
      );
      expect(root.querySelectorAll('tool-sets-panel')).to.have.length(1);
      return root.querySelector('tool-sets-panel')!.shadowRoot!;
    };
    const editor = await open();
    expect(editor.querySelector('tool-set-directory')).to.be.null;
    editor
      .querySelector<HTMLElement>('footer sl-button:not([variant="primary"])')!
      .click();
    await waitUntil(() => !root.querySelector('tool-sets-panel'));
    expect(root.querySelector('[name="display_name"]')).to.have.property(
      'value',
      'Reader'
    );
    await open();
    const panel = root.querySelector('tool-sets-panel')!;
    panel.dispatchEvent(
      new CustomEvent('tool-set-created', {
        detail: {
          ...docs,
          id: 'empty',
          slug: 'empty',
          name: 'Empty',
          members: [],
          include_builtins: false,
        },
      })
    );
    await waitUntil(() => root.querySelector('[data-empty-set]'));
    expect(root.querySelector(selected)).to.have.property('value', 'empty');
    expect(root.querySelector('[label="Owner"]')).to.have.property(
      'value',
      'owner'
    );
    expect(root.querySelector(registration)).to.have.property('disabled', true);
    expect(root.querySelector('section.notice')?.textContent).to.include(
      'Empty'
    );
    session.cache.dispose();
    await waitUntil(() => !root.querySelector('[name="display_name"]'));
    expect(root.querySelector(registration)).to.be.null;
  });

  it('reaches the inline editor by keyboard without horizontal overflow', async () => {
    await loadShoelaceTokens();
    const root = await custom(await dialog('docs'));
    await waitUntil(() => root.querySelector('sl-option[value="owner"]'));
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: width === 390 ? 844 : 900 });
      const form = root.querySelector<HTMLElement>('.wizard-shell')!;
      expect(form.scrollWidth).to.be.at.most(form.clientWidth + 1);
    }
    const create = root.querySelector<HTMLElement>('[data-create-set]')!;
    create.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() =>
      root.querySelector('tool-sets-panel')?.shadowRoot?.querySelector('form')
    );
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !root.querySelector('tool-sets-panel'));
    expect(root.querySelector('[name="usage"]')).to.exist;
  });
});
