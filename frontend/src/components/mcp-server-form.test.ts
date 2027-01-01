import { RUNNER_GUIDE_URL } from '../utils/internal-address';
import { html, fixture, expect, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';

import './mcp-server-form';
import type { MCPServerForm } from './mcp-server-form';

describe('MCPServerForm', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
    // Default stub so any unexpected fetch resolves; individual tests override via stubApi()
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  function stubApi(opts?: { createId?: string; updateId?: string }) {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (url.includes('/api/v1/mcp-servers') && method === 'POST') {
          return new Response(
            JSON.stringify({
              id: opts?.createId || 'new-server-1',
              name: 'Test Server',
              url: 'http://localhost:8001',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.match(/\/api\/v1\/mcp-servers\/[^/]+$/) && method === 'PUT') {
          return new Response(
            JSON.stringify({
              id: opts?.updateId || 'server-1',
              name: 'Updated Server',
              url: 'http://localhost:8002',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.includes('/api/v1/auth/refresh') && method === 'POST') {
          return new Response(
            JSON.stringify({
              access_token: 'new-access-token',
              refresh_token: 'new-refresh-token',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  }

  /** Requests that change something; the catalog read on open is not one. */
  function writes() {
    return fetchStub
      .getCalls()
      .filter((c) => ((c.args[1] as RequestInit)?.method || 'GET') !== 'GET');
  }

  async function createForm(server: object | null = null) {
    const el = (await fixture(
      html`<mcp-server-form
        .server=${server}
        .opened=${true}
      ></mcp-server-form>`
    )) as MCPServerForm;
    await el.updateComplete;
    if (!server) {
      (
        el.shadowRoot!.querySelector(
          '[data-catalog-id="custom"]'
        ) as HTMLElement
      ).click();
      await el.updateComplete;
    }
    return el;
  }

  describe('Form rendering', () => {
    it('renders Add MCP Server dialog when server is null', async () => {
      const el = await createForm(null);
      const dialog = el.shadowRoot?.querySelector('sl-dialog');
      expect(dialog).to.exist;
      expect(dialog?.getAttribute('label')).to.equal('Add MCP Server');

      const nameInput = el.shadowRoot?.querySelector('sl-input[name="name"]');
      expect(nameInput).to.exist;
      expect((nameInput as any)?.value).to.equal('');

      const urlInput = el.shadowRoot?.querySelector('sl-input[name="url"]');
      expect(urlInput).to.exist;
      expect((urlInput as any)?.value).to.equal('');

      const addButton = el.shadowRoot?.querySelector(
        'sl-button[variant="primary"]'
      );
      expect(addButton?.textContent?.trim()).to.equal('Add');
    });

    it('renders Edit MCP Server dialog when server is provided', async () => {
      const server = {
        id: 'server-1',
        name: 'My Server',
        url: 'http://localhost:8001',
        transport: 'http-streaming',
        auth_type: 'none',
      };
      const el = await createForm(server);
      const dialog = el.shadowRoot?.querySelector('sl-dialog');
      expect(dialog).to.exist;
      expect(dialog?.getAttribute('label')).to.equal('Edit MCP Server');

      const nameInput = el.shadowRoot?.querySelector('sl-input[name="name"]');
      expect((nameInput as any)?.value).to.equal('My Server');

      const urlInput = el.shadowRoot?.querySelector('sl-input[name="url"]');
      expect((urlInput as any)?.value).to.equal('http://localhost:8001');

      const saveButton = el.shadowRoot?.querySelector(
        'sl-button[variant="primary"]'
      );
      expect(saveButton?.textContent?.trim()).to.equal('Save');
    });

    it('keeps the optional OAuth settings folded for a custom server', async () => {
      const el = await createForm();
      (el as any).authType = 'oauth';
      await el.updateComplete;
      const advanced = el.shadowRoot!.querySelector(
        'sl-details.advanced'
      ) as any;
      expect(advanced.open).to.be.false;
      expect(advanced.querySelectorAll('sl-input')).to.have.length(4);
    });

    it('shows bearer token input when auth_type is bearer', async () => {
      const server = {
        id: 'server-1',
        name: 'My Server',
        url: 'http://localhost:8001',
        auth_type: 'bearer',
        auth_config: { token: 'secret-token' },
      };
      const el = await createForm(server);
      const bearerInput = el.shadowRoot?.querySelector(
        'sl-input[name="bearer_token"]'
      );
      expect(bearerInput).to.exist;
      expect((bearerInput as any)?.value).to.equal('secret-token');
    });
  });

  describe('Validation', () => {
    it('shows error when server name is empty on submit', async () => {
      const el = await createForm(null);
      (el as any).serverUrl = 'http://localhost:8001';
      (el as any).serverName = '';

      await (el as any).handleSave();
      await el.updateComplete;

      expect((el as any).errorMessage).to.equal('Server name is required');
      expect(writes()).to.be.empty;
      // Announced to screen readers, not only painted red.
      const error = el.shadowRoot?.querySelector('.error');
      expect(error?.getAttribute('role')).to.equal('alert');
      const name = el.shadowRoot!.querySelector('sl-input[name="name"]') as any;
      name.value = 'Example';
      name.dispatchEvent(new Event('sl-input', { bubbles: true }));
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('.error')).not.to.exist;
    });

    it('explains the transport in plain words, without roadmap jargon', async () => {
      const el = await createForm(null);
      const text = el.shadowRoot?.textContent ?? '';
      expect(text).to.not.contain('Phase 1B');
      expect(text).to.contain('Streamable HTTP');
      // No disabled field that cannot be changed.
      expect(el.shadowRoot?.querySelector('sl-input[name="transport"]')).to.not
        .exist;
    });

    it('shows error when server URL is empty on submit', async () => {
      const el = await createForm(null);
      (el as any).serverName = 'Test Server';
      (el as any).serverUrl = '';

      await (el as any).handleSave();
      await el.updateComplete;

      expect((el as any).errorMessage).to.equal('Server URL is required');
      expect(writes()).to.be.empty;
    });

    it('shows error when bearer auth selected but token is empty', async () => {
      const el = await createForm(null);
      (el as any).serverName = 'Test Server';
      (el as any).serverUrl = 'http://localhost:8001';
      (el as any).authType = 'bearer';
      (el as any).bearerToken = '';

      await (el as any).handleSave();
      await el.updateComplete;

      expect((el as any).errorMessage).to.equal(
        'Paste an API key or token from the provider to connect.'
      );
      expect(writes()).to.be.empty;
    });
  });

  describe('Submit', () => {
    it('calls createMCPServer and dispatches server-added when adding', async () => {
      stubApi({ createId: 'new-123' });
      const el = await createForm(null);
      (el as any).serverName = 'New Server';
      (el as any).serverUrl = 'http://localhost:8001';

      const listener = oneEvent(el, 'server-added');
      await (el as any).handleSave();
      const { detail } = await listener;

      const createCall = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes('/api/v1/mcp-servers') &&
            (c.args[1] as RequestInit)?.method === 'POST'
        );
      expect(createCall).to.exist;
      const body = JSON.parse(
        (createCall!.args[1] as RequestInit).body as string
      );
      expect(body.name).to.equal('New Server');
      expect(body.url).to.equal('http://localhost:8001');
      expect(detail.server.id).to.equal('new-123');
    });

    it('calls updateMCPServer and dispatches server-updated when editing', async () => {
      stubApi({ updateId: 'server-1' });
      const server = {
        id: 'server-1',
        name: 'Old Name',
        url: 'http://localhost:8001',
        transport: 'http-streaming',
        auth_type: 'none',
      };
      const el = await createForm(server);
      (el as any).serverName = 'Updated Name';
      (el as any).serverUrl = 'http://localhost:8002';

      const listener = oneEvent(el, 'server-updated');
      await (el as any).handleSave();
      const { detail } = await listener;

      const updateCall = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes('/api/v1/mcp-servers/server-1') &&
            (c.args[1] as RequestInit)?.method === 'PUT'
        );
      expect(updateCall).to.exist;
      const body = JSON.parse(
        (updateCall!.args[1] as RequestInit).body as string
      );
      expect(body.name).to.equal('Updated Name');
      expect(detail.server.id).to.equal('server-1');
    });

    it('dispatches close-modal with success=true after successful save', async () => {
      stubApi();
      const el = await createForm(null);
      (el as any).serverName = 'New Server';
      (el as any).serverUrl = 'http://localhost:8001';

      const listener = oneEvent(el, 'close-modal');
      await (el as any).handleSave();
      const { detail } = await listener;

      expect(detail.success).to.be.true;
    });

    it('shows error message when API fails', async () => {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          if (url.includes('/api/v1/mcp-servers') && method === 'POST') {
            return new Response(
              JSON.stringify({ detail: 'Server already exists' }),
              { status: 400, headers: { 'Content-Type': 'application/json' } }
            );
          }
          return new Response(JSON.stringify({}), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
      );

      const el = await createForm(null);
      (el as any).serverName = 'New Server';
      (el as any).serverUrl = 'http://localhost:8001';

      await (el as any).handleSave();
      await el.updateComplete;

      expect((el as any).errorMessage).to.be.a('string').and.not.be.empty;
    });
  });

  for (const server of [
    null,
    { id: 's1', name: 'Docs', url: 'https://a.test' },
  ])
    it(`explains a blocked address on ${server ? 'edit' : 'add'}`, async () => {
      const message = `This is an internal address. Use a runner: ${RUNNER_GUIDE_URL}`;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) =>
          ['POST', 'PUT'].includes(init?.method ?? '')
            ? Response.json(
                { detail: { code: 'internal_address', message } },
                { status: 422 }
              )
            : Response.json({})
      );
      const el = await createForm(server as any);
      (el as any).serverName = 'Docs';
      (el as any).serverUrl = 'http://127.0.0.1:8001';
      await (el as any).handleSave();
      await el.updateComplete;

      const alert = el.shadowRoot!.querySelector('.error[role="alert"]')!;
      expect(alert.textContent).to.contain('This is an internal address.');
      expect(alert.querySelector('a')!.href).to.equal(RUNNER_GUIDE_URL);
      const write = fetchStub
        .getCalls()
        .find((c) => ['POST', 'PUT'].includes(c.args[1]?.method))!;
      if (!server)
        expect(String(write.args[0])).to.contain('refuse_internal=true');
    });

  describe('Close modal', () => {
    it('dispatches close-modal event on cancel', async () => {
      const el = await createForm(null);
      const cancelButton = el.shadowRoot?.querySelector(
        '[slot="footer"] sl-button:not([variant="primary"])'
      );
      const listener = oneEvent(el, 'close-modal');
      cancelButton?.click();
      await listener;
    });

    it('dispatches close-modal on sl-request-close', async () => {
      const el = await createForm(null);
      const dialog = el.shadowRoot?.querySelector('sl-dialog');
      const listener = oneEvent(el, 'close-modal');
      dialog?.dispatchEvent(new CustomEvent('sl-request-close'));
      await listener;
    });
  });
  describe('Tool prefix and collisions (#1135)', () => {
    it('sends an explicit prefix and null when left empty', async () => {
      stubApi();
      const el = await createForm(null);
      (el as any).serverName = 'crm';
      (el as any).serverUrl = 'http://localhost:8001';
      await (el as any).handleSave();
      const first = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes('/api/v1/mcp-servers?') &&
            c.args[1]?.method === 'POST'
        );
      expect(JSON.parse(first!.args[1].body).tool_prefix).to.equal(null);

      fetchStub.resetHistory();
      const second = await createForm(null);
      (second as any).serverName = 'crm';
      (second as any).serverUrl = 'http://localhost:8001';
      (second as any).toolPrefix = 'crm';
      await (second as any).handleSave();
      const call = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes('/api/v1/mcp-servers?') &&
            c.args[1]?.method === 'POST'
        );
      expect(JSON.parse(call!.args[1].body).tool_prefix).to.equal('crm');
    });

    it('rejects an invalid prefix before any request', async () => {
      const el = await createForm(null);
      (el as any).serverName = 'crm';
      (el as any).serverUrl = 'http://localhost:8001';
      (el as any).toolPrefix = 'CRM-1';
      await (el as any).handleSave();
      expect((el as any).errorMessage).to.contain('Tool prefix');
      expect(writes()).to.be.empty;
    });

    it('shows the server warnings in the edit dialog', async () => {
      const warning =
        "Tool 'read_scope' on MCP server 'newer' is shadowed by MCP server 'older'.";
      const el = await createForm({
        id: 'server-2',
        name: 'newer',
        url: 'http://localhost:8002',
        auth_type: 'none',
        tool_prefix: null,
        warnings: [warning],
      });
      const box = el.shadowRoot?.querySelector(
        '[data-testid="mcp-server-warnings"]'
      );
      expect(box?.textContent).to.contain(warning);
      const prefix = el.shadowRoot?.querySelector(
        'sl-input[name="tool_prefix"]'
      );
      expect((prefix as any)?.value).to.equal('');
    });
  });
  it('saves a shared Classic edit without discovery access and requires the reviewed receipt', async () => {
    const server = {
      id: 'reports',
      name: 'Reports',
      url: 'https://example.com/mcp',
      status: 'active',
      auth_type: 'oauth',
      connection_mode: 'shared',
      connection_state: 'connected',
      grant_revision: 'current',
    };
    const path = '/api/v1/mcp-servers/reports/reviewed';
    const update = fetchStub.withArgs(path);
    update
      .onFirstCall()
      .resolves(Response.json({ ...server, grant_revision: undefined }));
    update
      .onSecondCall()
      .resolves(Response.json({ ...server, name: 'Exports' }));
    const edit = await createForm(server);
    edit['serverName'] = 'Exports';
    await edit.handleSave();
    expect(edit['errorMessage']).to.include('Refresh');
    await edit.handleSave();
    expect(writes()).to.have.length(1);
    const fresh = await createForm(server);
    fresh['serverName'] = 'Exports';
    const receipt = oneEvent(fresh, 'server-updated');
    await fresh.handleSave();
    expect((await receipt).detail.server.name).to.equal('Exports');
    expect(writes().map((call) => call.args[0])).to.deep.equal([path, path]);
    expect(JSON.parse(update.secondCall.args[1].body)).to.include({
      name: 'Exports',
      connection_mode: 'shared',
      expected_grant_revision: 'current',
    });
  });

  it('renames and prefixes a disabled server without enabling it or starting sign-in', async () => {
    const server = {
      id: 'disabled',
      name: 'Reports',
      url: 'https://example.com/mcp',
      status: 'disabled',
      auth_type: 'oauth',
      connection_state: 'disconnected',
    };
    const el = await createForm(server);
    Object.assign(el, { serverName: 'Monthly reports', toolPrefix: 'monthly' });
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    const connect = sinon.stub(el as any, '_startOAuthFlow').resolves();
    expect(el.shadowRoot!.querySelector('[data-testid="oauth-sign-in-note"]'))
      .not.to.exist;
    await el.handleSave();
    expect(update.firstCall.args[1]).to.include({
      name: 'Monthly reports',
      tool_prefix: 'monthly',
    });
    expect(update.firstCall.args[1]).not.to.have.property('status');
    expect(connect.called).to.be.false;
  });

  it('reactivates a previously failed connection when a replacement key is saved', async () => {
    const server = {
      id: 'failed',
      name: 'Reports',
      url: 'https://example.com/mcp',
      status: 'error',
      auth_type: 'bearer',
    };
    const el = await createForm(server);
    (el as any).bearerToken = 'synthetic-key';
    const update = sinon.stub().resolves({ ...server, status: 'active' });
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    await el.handleSave();
    expect(update.firstCall.args[1].status).to.equal('active');
  });
  it('keeps saved secrets write-only and saves explicit OAuth setup without reconnecting an unchanged grant', async () => {
    const server = {
      id: 'synthetic-oauth',
      name: 'Synthetic OAuth',
      url: 'https://resource.example.com/mcp',
      auth_type: 'oauth',
      connection_state: 'connected',
      auth_config: {
        client_id: 'synthetic-client',
        client_secret: '***REDACTED***',
        issuer: 'https://identity.example.com',
        scope: 'read write',
      },
    };
    const el = await createForm(server);
    expect((el as any).oauthClientSecret).to.equal('');
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    const connect = sinon.stub(el as any, '_startOAuthFlow').resolves();
    await el.handleSave();
    expect(connect.called).to.equal(false);
    const config = update.firstCall.args[1].auth_config;
    expect(config.client_id).to.equal('synthetic-client');
    expect(config.client_secret).to.equal('***REDACTED***');
    expect(config.issuer).to.equal('https://identity.example.com');
    expect(config.scope).to.equal('read write');
  });

  it('keeps grant introspection and scope approval when a bearer server is saved', async () => {
    const authConfig = {
      token: '***REDACTED***',
      on_insufficient_scope: 'request_approval',
      approval_workflow: '00000000-0000-4000-8000-000000000001',
      introspection: {
        endpoint: 'https://auth.example.com/oauth2/introspect',
        client_id: 'gateway-example',
        client_secret: '***REDACTED***',
      },
    };
    const server = {
      id: 'synthetic-bearer',
      name: 'Synthetic bearer',
      url: 'https://resource.example.com/mcp',
      auth_type: 'bearer',
      auth_config: authConfig,
    };
    const el = await createForm(server);
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };

    (el as any).serverName = 'Renamed bearer';
    await el.handleSave();
    expect(update.firstCall.args[1].auth_config).to.deep.equal(authConfig);

    el.opened = true;
    (el as any).bearerToken = 'synthetic-new-token';
    await el.handleSave();
    expect(update.secondCall.args[1].auth_config).to.deep.equal({
      ...authConfig,
      token: 'synthetic-new-token',
    });
  });

  it("does not carry another auth type's settings into a new bearer config", async () => {
    const server = {
      id: 'synthetic-oauth',
      name: 'Synthetic OAuth',
      url: 'https://resource.example.com/mcp',
      auth_type: 'oauth',
      auth_config: { client_id: 'synthetic-client' },
    };
    const el = await createForm(server);
    Object.assign(el, { authType: 'bearer', bearerToken: 'synthetic-token' });
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    await el.handleSave();
    expect(update.firstCall.args[1].auth_config).to.deep.equal({
      token: 'synthetic-token',
    });
  });

  it('says saving opens sign-in only for an OAuth server that is not connected', async () => {
    const base = {
      id: 'srv-1',
      name: 'crm',
      url: 'https://crm.example.com/mcp',
      auth_type: 'oauth',
      auth_config: {},
    };
    const note = (el: MCPServerForm) =>
      el.shadowRoot!.querySelector('[data-testid="oauth-sign-in-note"]');
    const disconnected = await createForm({
      ...base,
      connection_state: 'disconnected',
    });
    expect(note(disconnected)!.textContent).to.contain(
      "Saving opens the provider's sign-in page."
    );
    const connected = await createForm({
      ...base,
      connection_state: 'connected',
    });
    expect(note(connected)).to.equal(null);
  });

  it('saves an edited OAuth client configuration before opening consent', async () => {
    const server = {
      id: 'synthetic-oauth',
      name: 'Synthetic OAuth',
      url: 'https://resource.example.com/mcp',
      auth_type: 'oauth',
      connection_state: 'disconnected',
    };
    const el = await createForm(server);
    Object.assign(el, {
      oauthClientId: 'registered-client',
      oauthIssuer: 'https://identity.example.com',
      oauthScope: 'read write',
      oauthClientSecret: 'synthetic-new-secret',
    });
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    const connect = sinon.stub(el as any, '_startOAuthFlow').resolves();
    await el.handleSave(true);
    expect(update.firstCall.args[1].auth_config.client_secret).to.equal(
      'synthetic-new-secret'
    );
    expect(update.calledBefore(connect)).to.equal(true);
    expect(connect.calledOnceWithExactly(server.id)).to.equal(true);
  });

  for (const authConfig of [
    { client_id: 'synthetic-client', scopes: ['read', 'write'] },
    { client_id: 'synthetic-client', scope: ['read', 'write'] },
    { client_id: 'synthetic-client', scope: '', scopes: ['read'] },
    { client_id: 'synthetic-client' },
    { access_token: '***REDACTED***' },
  ]) {
    it(`preserves unchanged OAuth configuration on rename: ${JSON.stringify(authConfig)}`, async () => {
      const server = {
        id: 'synthetic-oauth',
        name: 'Synthetic OAuth',
        url: 'https://resource.example.com/mcp',
        auth_type: 'oauth',
        connection_state: 'connected',
        auth_config: authConfig,
      };
      const el = await createForm(server);
      (el as any).serverName = 'Renamed OAuth';
      const update = sinon.stub().resolves(server);
      (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
      await el.handleSave();
      expect(update.firstCall.args[1].auth_config).to.deep.equal(authConfig);
    });
  }

  it('replaces the saved scope alias when consent scopes are edited', async () => {
    const server = {
      id: 'synthetic-oauth',
      name: 'Synthetic OAuth',
      url: 'https://resource.example.com/mcp',
      auth_type: 'oauth',
      connection_state: 'connected',
      auth_config: { client_id: 'synthetic-client', scopes: ['read'] },
    };
    const el = await createForm(server);
    (el as any).oauthScope = 'read write';
    const update = sinon.stub().resolves(server);
    (el as any)._api = { ...(el as any)._api, updateMCPServer: update };
    await el.handleSave();
    expect(update.firstCall.args[1].auth_config).to.deep.equal({
      client_id: 'synthetic-client',
      scope: 'read write',
    });
  });
});
