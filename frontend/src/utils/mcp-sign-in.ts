import type { LitElement } from 'lit';
import {
  ApiError,
  fetchWithAuth,
  isTokenRefresh,
  onApiCachesInvalidated,
  tokenSubject,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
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

/** Limit the discovery status to known setup diagnostics. */
export function incompleteSignIn(server?: MCPServer | null): string | null {
  if (
    server?.auth_type !== 'oauth' ||
    server.status !== 'error' ||
    server.connection_state === 'connected'
  )
    return null;
  return safeSetupError(server.last_error) || 'Sign-in not completed.';
}

// A successful authorization can still be followed by a failed tool scan.
export function serverProblem(server: MCPServer): string | null {
  if (server.auth_type !== 'oauth') return server.last_error || null;
  if (server.status !== 'error') return null;
  return (
    incompleteSignIn(server) ||
    'Scan failed. Check the server and refresh its tools.'
  );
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

/** Leave drafts in place on temporary read failures. Never reuse a refusal. */
export function temporarySignInFailure(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  if (!(error instanceof Error) || !('status' in error)) return false;
  return (
    typeof error.status === 'number' &&
    (error.status === 429 || error.status >= 500)
  );
}

export async function verifySignInViewer(signal: AbortSignal): Promise<void> {
  const session = currentConsoleSession();
  if (!session) return;
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/users/me', {
    cache: 'no-store',
    passive: true,
    signal,
  });
  if (!response.ok)
    throw new ApiError('Connection access unavailable.', response.status);
  const user: UserProfile = await response.json();
  const { account, effectivePerson, person } = session.cache.scope;
  const permissions = (values?: string[] | null) =>
    values ? [...values].sort().join(',') : null;
  if (
    signal.aborted ||
    session.cache.disposed ||
    !user?.id ||
    user.enroll_only ||
    user.id !== effectivePerson ||
    (user.person_id || user.id) !== person ||
    user.account_id !== account ||
    (user.permissions != null && !Array.isArray(user.permissions)) ||
    permissions(user.permissions) !== permissions(session.permissions)
  )
    throw new Error('Connection access changed.');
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
    label: knownState(state) ? labels[state] : 'Status unavailable',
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

const messages: Record<string, string> = {
  authorization:
    'Sign-in ended before the provider granted access. Start sign-in again.',
  token_exchange:
    'Preloop could not exchange the provider’s sign-in code. Reconnect the account.',
  saving: 'The connection changed in Preloop during sign-in. Start again.',
  discovery:
    'Preloop could not read the provider’s sign-in settings. Check the server URL and try again.',
  callback_rejected:
    'The provider rejected the callback address for this Preloop instance. Use a client ID registered for this address in Advanced.',
  registration:
    'Preloop could not set up a sign-in client with the provider. Check the client settings in Advanced and try again.',
  setup:
    'Preloop could not open this saved connection. Refresh Tools and try again.',
};
const discovery = new Map([
  [
    'dns',
    'Preloop could not resolve the server hostname. Check the spelling of the server URL.',
  ],
  [
    'metadata_dns',
    'The server responded, but a hostname in its sign-in settings could not be resolved.',
  ],
  [
    'advertised',
    'The server advertised protected resource metadata, but Preloop could not retrieve it.',
  ],
  [
    'resource_mismatch',
    'The resource in the provider’s metadata does not match the server URL.',
  ],
  [
    'issuer_mismatch',
    'The authorization server returned a different issuer than expected.',
  ],
  [
    'issuer_root',
    'No authorization server metadata found at /.well-known/oauth-authorization-server or /.well-known/openid-configuration.',
  ],
  [
    'issuer_path',
    'No authorization server metadata found at /.well-known/oauth-authorization-server/{path}, /.well-known/openid-configuration/{path} or /{path}/.well-known/openid-configuration on the issuer.',
  ],
  [
    'no_metadata',
    'No sign-in metadata found at the server path or root. Preloop checked /.well-known/oauth-protected-resource, /.well-known/oauth-authorization-server and /.well-known/openid-configuration. Check that the server supports OAuth.',
  ],
  ['resource', 'The protected resource metadata is missing resource.'],
  [
    'authorization_servers',
    'The protected resource metadata is missing authorization_servers or lists an invalid server.',
  ],
  ['issuer', 'The authorization server metadata is missing issuer.'],
  [
    'authorization_endpoint',
    'The authorization server metadata is missing authorization_endpoint.',
  ],
  [
    'token_endpoint',
    'The authorization server metadata is missing token_endpoint.',
  ],
]);
/** Never carry a provider-supplied description or unknown code into a new URL. */
export function setupFailureParams(params: URLSearchParams): URLSearchParams {
  const failure = new URLSearchParams({ setup_mcp: 'error' });
  const stage = params.get('stage');
  if (stage && Object.prototype.hasOwnProperty.call(messages, stage))
    failure.set('stage', stage);
  const reason = params.get('reason');
  if (stage === 'discovery' && reason && discovery.has(reason))
    failure.set('reason', reason);
  return failure;
}

/** Render only known failure codes, never text returned by a provider. */
export function signInFailure(hashParams: URLSearchParams): string {
  const stage = hashParams.get('stage');
  return (
    (stage === 'discovery' && discovery.get(hashParams.get('reason') || '')) ||
    (stage &&
      Object.prototype.hasOwnProperty.call(messages, stage) &&
      messages[stage]) ||
    'Start sign-in again from the server.'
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
  let release: (() => void) | undefined;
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
      release = onApiCachesInvalidated((reason) => {
        if (reason !== 'refresh') retire();
      });
      window.addEventListener('auth-change', identityChanged);
      schedule();
    },
    hostDisconnected() {
      active = false;
      stop();
      dispose?.();
      release?.();
      window.removeEventListener('auth-change', identityChanged);
    },
  });
  return current;
}
