import type { LitElement } from 'lit';
import { isTokenRefresh, tokenSubject } from '../api';
import { currentConsoleSession } from '../console-session';
import type { MCPServer } from '../components/mcp-server-card';

/** Inventory sends a code. Setup still returns a potentially untrusted error. */
const discoveryMessages = new Map([
  ['incomplete', 'Sign-in not completed.'],
  ['cimd', 'Sign-in not completed. Client metadata document (CIMD).'],
  ['dcr', 'Sign-in not completed. Dynamic registration (DCR).'],
  ['saved', 'Sign-in not completed. Saved client ID.'],
  ['unavailable', 'Sign-in not completed. Registration method unavailable.'],
  [
    'discovery',
    'Sign-in not completed. Could not read the provider’s sign-in settings.',
  ],
  ['registration', 'Sign-in not completed. Client registration failed.'],
  [
    'callback',
    'Sign-in not completed. Dynamic registration (DCR) rejected the callback URL.',
  ],
  [
    'authorization',
    'Sign-in not completed. Could not create the authorization request.',
  ],
]);

export function discoveryDiagnostic(issue?: string | null): string | undefined {
  return issue ? discoveryMessages.get(issue) : undefined;
}

const setupMessages = new Set(discoveryMessages.values());

export function safeSetupError(error?: string | null): string | null {
  return error && setupMessages.has(error) ? error : null;
}

/** A pending callback can be replaced immediately, even before its expiry. */
export function incompleteSignIn(server?: MCPServer | null): string | null {
  if (
    server?.auth_type !== 'oauth' ||
    server.status !== 'error' ||
    server.connection_state === 'connected'
  )
    return null;
  const message = 'Sign-in not completed.';
  const detail = server.last_error;
  return detail?.startsWith(message + ' ') &&
    setupReasons.has(detail.slice(message.length + 1))
    ? detail
    : message;
}

export type ConnectionState =
  'disconnected' | 'connecting' | 'connected' | 'reconnect_required';

const labels: Record<ConnectionState, string> = {
  connected: 'Connected',
  reconnect_required: 'Needs sign-in',
  connecting: 'Sign-in in progress',
  disconnected: 'Not connected',
};

export function knownState(value: unknown): value is ConnectionState {
  return (
    typeof value === 'string' &&
    Object.prototype.hasOwnProperty.call(labels, value)
  );
}

const errors = new Set([
  'expired',
  'invalid_request',
  'unauthorized_client',
  'access_denied',
  'unsupported_response_type',
  'invalid_scope',
  'server_error',
  'temporarily_unavailable',
  'interaction_required',
  'login_required',
  'account_selection_required',
  'consent_required',
  'invalid_client',
  'invalid_redirect_uri',
  'invalid_grant',
  'invalid_target',
]);

/** Keep only public protocol codes, including on mixed-version reads. */
export function signInError(state: unknown, error: unknown): string | null {
  if (state !== 'reconnect_required' || !error) return null;
  return typeof error === 'string' && errors.has(error)
    ? error
    : 'authorization_failed';
}

export function personalServer(server: MCPServer): boolean {
  return (
    server.connection_mode === 'per_member' &&
    !server.is_shared &&
    server.status !== 'disabled'
  );
}

/** Only a personal grant can establish a member's sign-in. */
export function memberConnection(
  state?: ConnectionState | null,
  error?: string | null
): { label: string; connected: boolean; action: string } {
  const diagnostic = signInError(state, error);
  if (diagnostic) {
    const reason =
      diagnostic === 'expired'
        ? ' · Request expired'
        : diagnostic === 'authorization_failed'
          ? ''
          : ' · ' + diagnostic;
    return {
      label: 'Sign-in not completed' + reason,
      connected: false,
      action: 'Retry',
    };
  }
  return {
    label: knownState(state) ? labels[state] : 'Unavailable',
    connected: state === 'connected',
    action: !knownState(state)
      ? ''
      : state === 'disconnected'
        ? 'Sign in'
        : 'Reconnect',
  };
}

/** The catalog's Connected tab follows the identity used to call tools. */
export function isConnected(server: MCPServer): boolean {
  if (server.is_shared || server.status === 'disabled') return false;
  if (server.connection_mode === 'per_member')
    return memberConnection(server.member_connection_state).connected;
  return (
    server.status === 'active' &&
    (server.auth_type !== 'oauth' || server.connection_state === 'connected')
  );
}

/** One serialized watch per host, bound to the current membership and frame. */
export function watchPendingSignIns(
  host: LitElement,
  pending: () => boolean,
  refresh: (signal: AbortSignal) => Promise<void>,
  invalidate: () => void
): () => boolean {
  let timer: number | undefined;
  let request: AbortController | undefined;
  let active = false;
  let subject: string | null;
  let dispose: (() => void) | undefined;
  // Ten minutes for the transaction, 30 seconds for an exchange, one final read.
  const limit = 22;
  let remaining = limit;
  function stop(): void {
    window.clearTimeout(timer);
    timer = undefined;
    request?.abort();
    request = undefined;
    remaining = limit;
  }
  function retire(): void {
    if (!active) return;
    active = false;
    stop();
    invalidate();
  }
  function current(): boolean {
    const token = localStorage.getItem('accessToken');
    if (!token || tokenSubject(token) !== subject) retire();
    return active && host.isConnected;
  }
  function identityChanged(event: Event): void {
    if (!isTokenRefresh(event)) retire();
    else current();
  }
  function schedule(): void {
    if (!active || !host.isConnected || !pending()) return stop();
    if (timer !== undefined || request || !remaining || !current()) return;
    timer = window.setTimeout(async () => {
      timer = undefined;
      if (!current() || !pending()) return stop();
      --remaining;
      const controller = new AbortController();
      request = controller;
      try {
        await refresh(controller.signal);
      } finally {
        if (request === controller) {
          request = undefined;
          schedule();
        }
      }
    }, 30000);
  }
  host.addController({
    hostUpdated: schedule,
    hostConnected() {
      active = true;
      subject = tokenSubject(localStorage.getItem('accessToken'));
      dispose = currentConsoleSession()?.cache.onDispose(retire);
      window.addEventListener('auth-change', identityChanged);
      schedule();
    },
    hostDisconnected() {
      active = false;
      stop();
      dispose?.();
      window.removeEventListener('auth-change', identityChanged);
    },
  });
  return current;
}
