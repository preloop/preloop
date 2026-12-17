import '../components/mcp-server-form';
import '../components/mcp-setup-dialog';
import '../components/tools-editor-component';
import { expect, fixture, html } from '@open-wc/testing';
import { memberConnection, isConnected } from './mcp-sign-in';
import '../components/mcp-server-card';
import type { MCPServer } from '../components/mcp-server-card';

const server: MCPServer = {
  id: 'example',
  name: 'Calendar',
  url: 'https://example.com/mcp',
  status: 'active',
  transport: 'http-streaming',
  auth_type: 'oauth',
  connection_mode: 'per_member',
  connection_state: 'connected',
  created_at: '',
  updated_at: '',
};

describe('Member sign-in', () => {
  it('keeps discovery, personal state and server health independent', () => {
    expect(memberConnection('disconnected').label).to.equal('Not connected');
    expect(memberConnection('disconnected').action).to.equal('Sign in');
    expect(memberConnection('connecting').label).to.equal(
      'Sign-in in progress'
    );
    expect(memberConnection('reconnect_required').label).to.equal(
      'Needs sign-in'
    );
    expect(isConnected(server)).to.equal(false);
    expect(isConnected({ ...server, auth_type: 'api_key' })).to.equal(false);
    expect(
      isConnected({
        ...server,
        status: 'error',
        member_connection_state: 'connected',
      })
    ).to.equal(true);
    expect(isConnected({ ...server, connection_mode: 'shared' })).to.equal(
      true
    );
    expect(
      isConnected({ ...server, connection_mode: 'shared', status: 'error' })
    ).to.equal(false);
  });

  for (const tag of ['directory', 'card', 'group', 'edit', 'dialog']) {
    it(`offers personal sign-in on the ${tag} even with active discovery`, async () => {
      const row = { ...server, member_connection_state: 'disconnected' };
      const el = await fixture<HTMLElement>(
        tag === 'card'
          ? html`<mcp-server-card .server=${row}></mcp-server-card>`
          : tag === 'edit'
            ? html`<mcp-server-form .server=${row}></mcp-server-form>`
            : tag === 'dialog'
              ? html`<mcp-setup-dialog
                  .servers=${[row]}
                  open
                ></mcp-setup-dialog>`
              : html`<tools-editor-component
                  .serverDirectory=${tag === 'directory'}
                  .mcpServers=${[row]}
                ></tools-editor-component>`
      );
      const root = el.shadowRoot!;
      const summary = root.querySelector('upstream-connections')?.shadowRoot;
      expect(summary?.textContent).to.contain('Not connected');
      expect(summary?.textContent).to.contain('Sign in');
      expect(root.querySelector('[data-testid="oauth-disconnect"]')).to.be.null;
      expect(root.querySelector('[data-testid="oauth-connection-state"]')).to.be
        .null;
      if (tag === 'edit') expect(root.textContent).to.contain('Discovery');
    });
  }
});
