import type { MCPServer } from '../components/mcp-server-card';

/** A pending callback can be replaced immediately, even before its expiry. */
export function incompleteSignIn(server?: MCPServer | null): string | null {
  if (
    server?.auth_type !== 'oauth' ||
    server.status !== 'error' ||
    server.connection_state === 'connected'
  )
    return null;
  return server.last_error || 'Sign-in not completed.';
}

export type ConnectionState =
  'disconnected' | 'connecting' | 'connected' | 'reconnect_required';

const labels: Record<ConnectionState, string> = {
  connected: 'Connected',
  reconnect_required: 'Needs sign-in',
  connecting: 'Sign-in in progress',
  disconnected: 'Not connected',
};

/** Only a personal grant can establish a member's sign-in. */
export function memberConnection(state?: ConnectionState | null): {
  label: string;
  connected: boolean;
  action: string;
} {
  return {
    label: state == null ? 'Unavailable' : labels[state],
    connected: state === 'connected',
    action: !state || state === 'disconnected' ? 'Sign in' : 'Reconnect',
  };
}

/** The catalog's Connected tab follows the identity used to call tools. */
export function isConnected(server: MCPServer): boolean {
  if (server.connection_mode === 'per_member')
    return memberConnection(server.member_connection_state).connected;
  return (
    server.status === 'active' &&
    (server.auth_type !== 'oauth' || server.connection_state === 'connected')
  );
}
