import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { MCPSetupDialog, mcpSetupCommand } from './mcp-setup-dialog';
import './mcp-setup-dialog';
import { MCP_SETUP_CLIENTS, mcpSignInSetup } from '../utils/ide-configs';

describe('Connect an agent', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-access-token'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  for (const selected of [true, false]) {
    it(
      'uses the scoped setup projection on passive refresh, selected ' +
        selected,
      async () => {
        const session = {
          enabled: true,
          permissions: null,
          cache: new ConsoleReadCache({
            person: 'self',
            effectivePerson: 'self',
            account: 'account',
            scope: 'account',
            accessRevision: 'one',
          }),
        };
        setConsoleSession(session);
        const access = { can_manage: true, assignments: [] };
        const server = {
          id: 'calendar',
          name: 'Calendar',
          auth_type: 'oauth',
          connection_mode: 'per_member',
          member_connection_state: 'connecting',
        };
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        const reads: string[] = [];
        sinon.stub(window, 'fetch').callsFake(async (url, init) => {
          const path = String(url);
          reads.push(path);
          if ((init?.method ?? 'GET') !== 'GET')
            throw new Error('Unexpected request');
          if (path.endsWith('/users/me'))
            return Response.json({
              id: 'self',
              account_id: 'account',
              permissions: null,
            });
          if (path.endsWith('/tool-sets/mine')) return Response.json(access);
          if (
            path.endsWith(
              '/connections/setup' + (selected ? '?selection=set' : '')
            )
          )
            return Response.json({
              member: 'self',
              bound: null,
              slug: selected ? 'limited' : null,
              sets: [{ id: 'set', slug: 'limited' }],
              servers: [
                {
                  id: 'calendar',
                  name: 'Calendar',
                  auth: 'oauth',
                  mode: 'per_member',
                  state: 'reconnect_required',
                  sign_in_error: 'expired',
                },
              ],
            });
          throw new Error('Unscoped read');
        });
        try {
          const el = await fixture<MCPSetupDialog>(
            html`<mcp-setup-dialog
              open
              .clientSession=${session}
              .clientAccess=${access}
              .servers=${[server]}
              .setId=${selected ? 'set' : ''}
              .setSlug=${selected ? 'limited' : ''}
            ></mcp-setup-dialog>`
          );
          await clock.tickAsync(30050);
          for (
            let i = 0;
            i < 12 && el.servers[0].member_connection_state === 'connecting';
            i++
          )
            await clock.tickAsync(10);
          expect(
            el.shadowRoot!.querySelector('upstream-connections')?.shadowRoot
              ?.textContent
          ).to.contain('Request expired');
          expect(
            reads.filter((path) => path.includes('/connections/setup'))
          ).to.have.length(1);
          await clock.tickAsync(60000);
          expect(reads.some((path) => path.includes('/mcp-servers'))).to.be
            .false;
        } finally {
          clock.restore();
          setConsoleSession(null);
        }
      }
    );
  }

  it('opens the managed custom wizard and discards it on close', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json([]));
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    const root = el.shadowRoot!;
    expect(
      root.querySelector('sl-option[value="custom"]')?.textContent
    ).to.include('Custom agent or any MCP client');
    const select = root.querySelector<HTMLSelectElement>(
      'sl-select[label="Agent"]'
    )!;
    select.value = 'custom';
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const wizard = root.querySelector(
      'preloop-deploy-wizard[initial-path="custom"]'
    )!;
    expect(wizard.shadowRoot!.textContent).to.include('Name the agent');
    expect(root.querySelector('[data-create-key]')).to.be.null;
    expect(fetch.calledWithMatch(sinon.match(/api-keys$/))).to.be.false;
    const back = wizard.shadowRoot!.querySelector<HTMLElement>('.wizard-back')!;
    await waitUntil(() => !!back.shadowRoot?.querySelector('button'));
    back.click();
    await el.updateComplete;
    const again = root.querySelector<HTMLSelectElement>(
      'sl-select[label="Agent"]'
    )!;
    again.value = 'custom';
    again.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(root.querySelector('preloop-deploy-wizard')).to.exist;
    el.open = false;
    await el.updateComplete;
    expect(root.querySelector('preloop-deploy-wizard')).to.be.null;
  });

  describe('Custom agent endpoint preview', () => {
    const permissions = ['manage_own_agents', 'manage_account'];
    let preview: Promise<void> | undefined;

    function publishReader(grants: string[]): void {
      setConsoleSession({
        enabled: true,
        permissions: grants,
        cache: new ConsoleReadCache({
          person: 'member',
          effectivePerson: 'member',
          account: 'account',
          scope: 'account',
          accessRevision: grants.join(','),
        }),
      });
    }

    beforeEach(() => {
      publishReader(permissions);
      invalidateUserProfileCache();
      preview = undefined;
      sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        if ((init?.method ?? 'GET') !== 'GET')
          throw new Error('Unexpected write');
        if (String(url).endsWith('/auth/users/me'))
          return Response.json({
            id: 'member',
            account_id: 'account',
            permissions,
          });
        if (String(url).endsWith('/tool-sets/callers'))
          return Response.json([
            { id: 'other', kind: 'users', name: 'Other member' },
          ]);
        if (String(url).endsWith('/tool-sets'))
          return Response.json([
            {
              id: 'active',
              name: 'Documents',
              slug: 'docs',
              enabled: true,
              include_builtins: true,
              members: [],
            },
          ]);
        if (String(url).endsWith('/tools/summary')) {
          await preview;
          return Response.json([{ source: 'builtin', name: 'list_documents' }]);
        }
        return Response.json([]);
      });
    });

    afterEach(() => {
      setConsoleSession(null);
      invalidateUserProfileCache();
    });

    function select(root: ShadowRoot, label: string, value: string): void {
      const field = root.querySelector<HTMLSelectElement>(
        `sl-select[label="${label}"]`
      )!;
      field.value = value;
      field.dispatchEvent(new Event('sl-change'));
    }

    async function openCustom(discovery: boolean): Promise<{
      dialog: MCPSetupDialog;
      wizard: HTMLElementTagNameMap['preloop-deploy-wizard'];
    }> {
      const dialog = await fixture<MCPSetupDialog>(
        html`<mcp-setup-dialog
          open
          .initialMode=${discovery ? 'discovery' : 'native'}
        ></mcp-setup-dialog>`
      );
      dialog.shadowRoot!.querySelector<HTMLElement>('#agent')!.focus();
      select(dialog.shadowRoot!, 'Agent', 'custom');
      await dialog.updateComplete;
      const wizard = dialog.shadowRoot!.querySelector('preloop-deploy-wizard')!;
      await waitUntil(
        () => !!wizard.shadowRoot?.querySelector('sl-option[value="active"]')
      );
      return { dialog, wizard };
    }

    it('moves from Custom to the name and continues to usage', async () => {
      const { wizard } = await openCustom(false);
      const root = wizard.shadowRoot!;
      expect(root.activeElement?.getAttribute('name')).to.equal('display_name');
      await sendKeys({ press: 'Tab' });
      expect(root.activeElement?.getAttribute('name')).to.equal('usage');
    });

    it('restores the tool set selector when its preview is ready', async () => {
      const { wizard } = await openCustom(true);
      const root = wizard.shadowRoot!;
      const field = root.querySelector<HTMLElementTagNameMap['sl-select']>(
        'sl-select[label="Tool set"]'
      )!;
      field.focus();
      select(root, 'Tool set', 'active');
      await wizard.updateComplete;
      await waitUntil(() => !field.disabled);
      expect(field.value).to.equal('active');
      expect(root.activeElement).to.equal(field);
      expect(root.querySelector('.notice sl-switch')).to.have.property(
        'checked',
        false
      );
      await sendKeys({ press: 'Tab' });
      expect(root.activeElement).to.equal(
        root.querySelector('[data-create-set]')
      );
    });

    it('keeps focus on a new field while the tool set preview loads', async () => {
      const { wizard } = await openCustom(false);
      const root = wizard.shadowRoot!;
      let finish!: () => void;
      preview = new Promise((resolve) => (finish = resolve));
      const field = root.querySelector<HTMLElementTagNameMap['sl-select']>(
        'sl-select[label="Tool set"]'
      )!;
      field.focus();
      select(root, 'Tool set', 'active');
      await waitUntil(() => field.disabled);
      const usage = root.querySelector<HTMLElement>('[name="usage"]')!;
      usage.focus();
      finish();
      await waitUntil(() => !field.disabled);
      expect(root.activeElement).to.equal(usage);
    });

    it('requires a fresh discovery choice for each scope and keeps it on inline cancel', async () => {
      const { wizard } = await openCustom(true);
      const root = wizard.shadowRoot!;
      const toggle = () =>
        root.querySelector<HTMLInputElement>('.notice sl-switch')!;
      const preview = (path: string, enabled: boolean): void => {
        expect(root.querySelector('.notice code')?.textContent).to.equal(
          location.origin + '/mcp/v1' + path + (enabled ? '/discovery' : '')
        );
        expect(toggle()).to.have.property('checked', enabled);
      };
      preview('', true);
      select(root, 'Tool set', 'active');
      // Until this render the button still looks enabled. Without it a slow
      // tool preview is still loading at the click below, which is then lost.
      await wizard.updateComplete;
      await waitUntil(
        () =>
          !root.querySelector<HTMLButtonElement>('[data-create-set]')!.disabled
      );
      await wizard.updateComplete;
      preview('/sets/docs', false);
      toggle().focus();
      await sendKeys({ press: 'Space' });
      await wizard.updateComplete;
      preview('/sets/docs', true);
      root.querySelector<HTMLElement>('[data-create-set]')!.click();
      await waitUntil(
        () =>
          !!root
            .querySelector('tool-sets-panel')
            ?.shadowRoot?.querySelector('footer')
      );
      const panel = root.querySelector('tool-sets-panel')!;
      panel
        .shadowRoot!.querySelector<HTMLElement>(
          'footer sl-button:not([type="submit"])'
        )!
        .click();
      await waitUntil(() => !root.querySelector('tool-sets-panel'));
      expect(root.querySelector('tool-sets-panel')).to.be.null;
      preview('/sets/docs', true);
      select(root, 'Tool set', 'account');
      await wizard.updateComplete;
      preview('', false);
    });

    it('returns keyboard focus to Agent without changing the original discovery choice', async () => {
      const { dialog, wizard } = await openCustom(false);
      const root = wizard.shadowRoot!;
      root.querySelector<HTMLElement>('.notice sl-switch')!.click();
      await wizard.updateComplete;
      expect(root.textContent).to.contain('/mcp/v1/discovery');
      root.querySelector<HTMLElement>('.wizard-back')!.focus();
      await sendKeys({ press: 'Enter' });
      const client = dialog.shadowRoot!;
      await waitUntil(
        () => client.activeElement?.getAttribute('label') === 'Agent'
      );
      expect(client.activeElement).to.have.property('value', 'claude-code');
      expect(client.querySelector('sl-switch')).to.have.property(
        'checked',
        false
      );
      expect(client.textContent).not.to.include('/discovery');
    });

    it('resets discovery on owner and usage changes', async () => {
      const { wizard } = await openCustom(true);
      const root = wizard.shadowRoot!;
      const toggle = () =>
        root.querySelector<HTMLInputElement>('.notice sl-switch');
      select(root, 'Owner', 'other');
      await wizard.updateComplete;
      expect(toggle()).to.have.property('checked', false);
      toggle()!.click();
      await wizard.updateComplete;
      expect(toggle()).to.have.property('checked', true);
      select(root, 'What will this agent use?', 'models');
      await wizard.updateComplete;
      expect(toggle()).to.be.null;
      select(root, 'What will this agent use?', 'both');
      await wizard.updateComplete;
      expect(toggle()).to.have.property('checked', false);
    });

    it('withdraws discovery when the same reader loses permission', async () => {
      const { dialog, wizard } = await openCustom(false);
      const root = wizard.shadowRoot!;
      const toggle = root.querySelector<HTMLElement>('.notice sl-switch')!;
      expect(toggle).to.have.property('checked', false);
      toggle.click();
      await wizard.updateComplete;
      expect(root.textContent).to.contain('/mcp/v1/discovery');
      publishReader(['manage_account']);
      await dialog.updateComplete;
      expect(dialog.isConnected).to.be.true;
      expect(dialog.shadowRoot!.querySelector('[role="alert"]')).to.exist;
      expect(
        dialog.shadowRoot!.querySelector('preloop-deploy-wizard, sl-switch')
      ).to.be.null;
    });
  });

  it('uses the selected client and instance for direct MCP setup', () => {
    const origin = 'https://preloop.example.com';
    const key = 'example-key';
    expect(mcpSetupCommand('Gemini CLI', key, origin)).to.include(
      'gemini mcp add --transport http --scope user'
    );
    expect(mcpSetupCommand('Codex CLI', key, origin)).to.include(
      '--bearer-token-env-var PRELOOP_MCP_KEY'
    );
    const code = mcpSetupCommand('VS Code', key, origin);
    expect(code).to.include('code --add-mcp');
    expect(code).to.include(origin + '/mcp/v1');
    const cursor = mcpSetupCommand('Cursor', key, origin);
    const config = cursor.match(/config=([^']+)/)![1];
    expect(JSON.parse(atob(decodeURIComponent(config)))).to.deep.equal({
      url: origin + '/mcp/v1',
      headers: { Authorization: 'Bearer example-key' },
    });
  });

  it('uses the MCP URL without a bearer header for every sign-in setup', () => {
    const origin = 'https://preloop.example.com';
    for (const client of Object.values(MCP_SETUP_CLIENTS)) {
      const { code } = mcpSignInSetup(client, origin);
      if (client === 'Cursor') {
        const config = code.match(/config=([^']+)/)![1];
        expect(JSON.parse(atob(decodeURIComponent(config)))).to.deep.equal({
          url: origin + '/mcp/v1',
        });
      } else {
        expect(code).to.include(origin + '/mcp/v1');
      }
      expect(code).not.to.include('Authorization');
    }
    expect(mcpSignInSetup('Codex CLI', origin).code).to.include(
      'codex mcp login preloop'
    );
    expect(
      mcpSignInSetup('Claude Desktop / Claude web', origin).instructions
    ).to.include('Register automatically');
  });

  function setupSession(mcpCodeMode: boolean) {
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      account: 'account',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache,
      mcpCodeMode,
    });
  }

  it('requires both runtime and account availability and fails closed on errors', async () => {
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json({ enabled: false }));
    fetch.onSecondCall().resolves(new Response(null, { status: 503 }));
    try {
      for (const [index, enabled] of [false, true, true].entries()) {
        setupSession(enabled);
        const el = await fixture<MCPSetupDialog>(
          html`<mcp-setup-dialog open></mcp-setup-dialog>`
        );
        await nextFrame();
        expect(fetch.callCount).to.equal(index);
        expect(el.shadowRoot!.querySelector('option[value=code]')).not.to.exist;
        expect(el.shadowRoot!.querySelector('sl-switch')).to.exist;
        el.remove();
      }
    } finally {
      setConsoleSession(null);
    }
  });

  it('offers read-only Code Mode only when available and preserves the scope', async () => {
    setupSession(true);
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json({ enabled: true }));
    try {
      for (const slug of ['', 'support']) {
        const el = await fixture<MCPSetupDialog>(
          html`<mcp-setup-dialog .setSlug=${slug}></mcp-setup-dialog>`
        );
        const root = el.shadowRoot!;
        const shown = new Promise((resolve) =>
          root
            .querySelector('sl-dialog')!
            .addEventListener('sl-after-show', resolve, { once: true })
        );
        el.open = true;
        await shown;
        await waitUntil(() => !!root.querySelector('option[value=code]'));
        expect(String(fetch.firstCall.args[0])).to.equal(
          '/api/v1/mcp/executions/availability'
        );
        expect(
          new Headers(fetch.firstCall.args[1]?.headers).get('Authorization')
        ).to.equal('Bearer test-access-token');
        const control = root.querySelector('select')!;
        expect(control.value).to.equal('native');
        control.focus();
        expect(root.activeElement).to.equal(control);
        await sendKeys({ press: 'c' });
        expect(control.value).to.equal('code');
        await el.updateComplete;
        expect(root.activeElement).to.equal(control);
        const url =
          location.origin + '/mcp/v1' + (slug ? '/sets/' + slug : '') + '/code';
        expect(
          root.querySelector<HTMLInputElement>(
            'sl-copy-button[copy-label="Copy Code Mode URL"]'
          )?.value
        ).to.equal(url);
        expect(
          root.querySelector<HTMLInputElement>(
            'sl-copy-button[copy-label="Copy sign-in command"]'
          )?.value
        ).to.include(url);
        expect(root.querySelector('a[href="/console/code-executions"]')).to
          .exist;
        control.value = 'discovery';
        control.dispatchEvent(new Event('change'));
        await el.updateComplete;
        expect(root.textContent).to.include('/discovery');
        expect(root.querySelector('a[href="/console/code-executions"]')).not.to
          .exist;
        el.remove();
      }
    } finally {
      setConsoleSession(null);
    }
  });

  it('opts into discovery for just the chosen endpoint and copies its URL', async () => {
    for (const slug of ['', 'support']) {
      const el = await fixture<MCPSetupDialog>(
        html`<mcp-setup-dialog open .setSlug=${slug}></mcp-setup-dialog>`
      );
      const root = el.shadowRoot!;
      const url = location.origin + '/mcp/v1' + (slug ? '/sets/' + slug : '');
      expect(root.textContent).to.include(url);
      expect(root.textContent).not.to.include('/discovery');
      expect(root.querySelector('option[value=code]')).not.to.exist;
      const toggle = root.querySelector<HTMLInputElement>('sl-switch')!;
      toggle.checked = true;
      toggle.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      const copy = root.querySelector<HTMLInputElement>(
        'sl-copy-button[copy-label="Copy discovery URL"]'
      );
      expect(copy?.value).to.equal(url + '/discovery');
      const signIn = root.querySelector<HTMLInputElement>(
        'sl-copy-button[copy-label="Copy sign-in command"]'
      );
      expect(signIn?.value).to.include(url + '/discovery');
      el.open = false;
      await el.updateComplete;
      expect(root.textContent).not.to.include('/discovery');
    }
  });

  it('links to client management without loading client records', async () => {
    const fetch = sinon.stub(window, 'fetch');
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    expect(
      el.shadowRoot!.querySelector('a[href="/console/tools?tab=clients"]')
        ?.textContent
    ).to.include('Manage connected clients');
    expect(fetch.calledWithMatch(sinon.match(/connected-mcp-clients$/))).to.be
      .false;
  });

  it('starts on project sign-in and lets Claude Code users choose user scope', async () => {
    const fetch = sinon.stub(window, 'fetch').callThrough();
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    const root = el.shadowRoot!;
    expect(root.textContent).to.include('approval hooks');
    expect(root.textContent).to.include('Preloop runner');
    expect(root.textContent).to.include('--scope project');
    expect(root.textContent).to.include('New MCP server found');
    const scope = root.querySelector<HTMLSelectElement>('.scope')!;
    scope.value = 'user';
    scope.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(root.textContent).to.include('--scope user');
    expect(
      fetch
        .getCalls()
        .some(({ args }) => String(args[0]).endsWith('/auth/api-keys'))
    ).to.be.false;
  });

  it('renders sign-in in the console dialog for each selectable client', async () => {
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    const root = el.shadowRoot!;
    const select = root.querySelector<HTMLSelectElement>(
      'sl-select[label="Agent"]'
    )!;
    for (const [id, client] of Object.entries(MCP_SETUP_CLIENTS)) {
      select.value = id;
      select.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      const { code, instructions } = mcpSignInSetup(
        client,
        window.location.origin
      );
      expect(root.querySelector('pre')!.textContent).to.equal(code);
      expect(root.textContent).to.include(instructions);
    }
  });

  it('retires the prior command and key when an open selection loses authority', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .rejects(new Error('Unexpected request'));
    const dialog = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog
        open
        setSlug="docs"
        setId="selection"
      ></mcp-setup-dialog>`
    );
    const root = dialog.shadowRoot!;
    Object.assign(dialog, { key: 'synthetic' });
    await dialog.updateComplete;
    expect(root.querySelector('[data-command]')?.textContent).to.include(
      '/sets/docs'
    );
    dialog.setupBlocker = 'Checking tool set access…';
    await dialog.updateComplete;
    expect(
      root.querySelector(
        'pre,sl-select,[data-create-key],preloop-deploy-wizard'
      )
    ).to.be.null;
    dialog.setId = dialog.setSlug = dialog.setupBlocker = '';
    await dialog.updateComplete;
    expect(root.querySelector('[role=alert]')).to.exist;
    expect(root.querySelector('pre,[data-create-key],sl-copy-button')).to.be
      .null;
    expect(dialog['key']).to.equal('');
    expect(fetch.called).false;
  });

  it('withholds the command if the instance returns a broader key', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ key: 'example-broad-key', scopes: ['*'] }));
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-create-key]'
    )!.click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    expect(el.shadowRoot!.textContent).not.to.include('example-broad-key');
    expect(el.shadowRoot!.querySelector('[data-command]')).not.to.exist;
  });

  it('creates an MCP key only when requested and shows a user-scoped command', async () => {
    sinon.stub(crypto, 'randomUUID').value(undefined);
    const requests: RequestInit[] = [];
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (!String(url).endsWith('/auth/api-keys')) return new Response('');
      requests.push(init || {});
      return Response.json({
        key: 'example-mcp-key',
        scopes: ['mcp:read', 'mcp:write'],
      });
    });
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    expect(requests).to.be.empty;
    const button =
      el.shadowRoot!.querySelector<HTMLButtonElement>('[data-create-key]');
    expect(button).to.exist;
    button!.click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[data-command]'));
    expect(requests).to.have.length(1);
    const body = JSON.parse(String(requests[0].body));
    expect(body.purpose).to.equal('mcp_client');
    expect(body.scopes).to.deep.equal(['mcp:read', 'mcp:write']);
    const command =
      el.shadowRoot!.querySelector('[data-command]')!.textContent!;
    expect(command).to.include('claude mcp add --transport http --scope user');
    expect(command).to.include('/mcp/v1');
    expect(command).to.include('Authorization: Bearer example-mcp-key');
    el.open = false;
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).not.to.include('example-mcp-key');
  });
});
