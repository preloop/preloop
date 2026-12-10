import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { MCPSetupDialog, mcpSetupCommand } from './mcp-setup-dialog';
import './mcp-setup-dialog';
import { MCP_SETUP_CLIENTS, mcpSignInSetup } from '../utils/ide-configs';

describe('Connect an agent', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-access-token'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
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

  it('lists signed-in clients and their usage when expanded', async () => {
    sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(
          JSON.stringify([
            {
              client_name: 'Records client',
              user_name: 'Test member',
              first_use: null,
              last_use: null,
              tool_calls: 0,
            },
          ])
        )
    );
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    const details = el.shadowRoot!.querySelector(
      'sl-details[summary="Connected clients"]'
    )!;
    details.dispatchEvent(new Event('sl-show'));
    await waitUntil(() => details.textContent?.includes('Records client'));
    expect(details.textContent).to.include('Test member');
    expect(details.textContent).to.include('Tool calls: 0');
    expect(details.textContent).to.include('Revoke');
  });

  it('refreshes an expanded client list on reopen', async () => {
    let calls = 0;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/connected-mcp-clients')) calls++;
      return new Response(JSON.stringify([]));
    });
    const el = await fixture<MCPSetupDialog>(
      html`<mcp-setup-dialog open></mcp-setup-dialog>`
    );
    const details = el.shadowRoot!.querySelector(
      'sl-details[summary="Connected clients"]'
    ) as any;
    details.open = true;
    await waitUntil(() => calls === 1);
    el.open = false;
    await el.updateComplete;
    el.open = true;
    await waitUntil(() => calls === 2);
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
