import type { LitElement } from 'lit';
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
export function memberConnection(
  state?: ConnectionState | null,
  error?: string | null
): {
  label: string;
  connected: boolean;
  action: string;
} {
  if (state === 'reconnect_required' && error) {
    const reason =
      error === 'expired'
        ? ' · Request expired'
        : error === 'authorization_failed'
          ? ''
          : ' · ' + error;
    return {
      label: 'Sign-in not completed' + reason,
      connected: false,
      action: 'Retry',
    };
  }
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

/** Refresh only pending sign-ins. The server owns expiry and callback state. */
export function watchPendingSignIns(
  host: LitElement,
  pending: () => boolean,
  refresh: () => Promise<void>
): void {
  let timer: number | undefined;
  let loading = false;
  function stop(): void {
    window.clearTimeout(timer);
    timer = undefined;
  }
  function schedule(): void {
    if (!host.isConnected || !pending()) return stop();
    if (timer !== undefined || loading) return;
    timer = window.setTimeout(async () => {
      timer = undefined;
      loading = true;
      try {
        await refresh();
      } finally {
        loading = false;
        schedule();
      }
    }, 30000);
  }
  host.addController({
    hostUpdated: schedule,
    hostConnected: schedule,
    hostDisconnected: stop,
  });
}
