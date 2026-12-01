import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { MCPSetupDialog, mcpSetupCommand } from './mcp-setup-dialog';
import './mcp-setup-dialog';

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
