import '../components/mcp-server-form';
import '../components/mcp-setup-dialog';
import '../components/tools-editor-component';
import { expect, fixture, html } from '@open-wc/testing';
import {
  memberConnection,
  isConnected,
  incompleteSignIn,
  serverProblem,
} from './mcp-sign-in';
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

  it('keeps scan failures distinct without copying provider text', () => {
    const row = {
      ...server,
      status: 'error',
      last_error: 'private provider detail',
    };
    expect(serverProblem(row)).to.contain('Scan failed');
    expect(serverProblem(row)).not.to.contain('private');
    expect(serverProblem({ ...row, status: 'active' })).to.be.null;
    expect(serverProblem({ ...row, connection_state: 'connecting' })).to.equal(
      'Sign-in not completed.'
    );
  });

  it('distinguishes unfinished OAuth from a rejected credential', () => {
    const expired = memberConnection('reconnect_required', 'expired');
    expect(expired.label).to.contain('Sign-in not completed');
    expect(expired.action).to.equal('Retry');
    expect(memberConnection('reconnect_required').action).to.equal('Reconnect');
    expect(memberConnection('connected', 'expired').label).to.equal(
      'Connected'
    );
  });

  it('only displays known diagnostics and recognizes missing state', () => {
    expect(
      memberConnection('reconnect_required', 'private detail').label
    ).to.equal('Sign-in not completed');
    expect(
      memberConnection('reconnect_required', 'constructor').label
    ).to.equal('Sign-in not completed');
    expect(memberConnection('future' as never).label).to.equal(
      'Status unavailable'
    );
    expect(
      incompleteSignIn({
        ...server,
        status: 'error',
        connection_state: 'connecting',
        last_error: 'Sign-in not completed. private detail',
      })
    ).to.equal('Sign-in not completed.');
  });

  for (const tag of ['directory', 'card', 'group', 'edit', 'dialog']) {
    for (const [state, label, action] of [
      ['disconnected', 'Not connected', 'Sign in'],
      ['reconnect_required', 'Sign-in not completed · access_denied', 'Retry'],
    ] as const) {
      it(`offers ${action} on the ${tag} even with active discovery`, async () => {
        const row = {
          ...server,
          member_connection_state: state,
          member_sign_in_error:
            state === 'reconnect_required' ? 'access_denied' : null,
        };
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
        expect(summary?.textContent).to.contain(label);
        expect(summary?.textContent).to.contain(action);
        expect(root.querySelector('[data-testid="oauth-disconnect"]')).to.be
          .null;
        expect(root.querySelector('[data-testid="oauth-connection-state"]')).to
          .be.null;
        if (tag === 'edit') expect(root.textContent).to.contain('Discovery');
      });
    }
  }
});
