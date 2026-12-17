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
  return safeSetupError(server.last_error) || 'Sign-in not completed.';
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

/** Only a personal grant can establish a member's sign-in. */
export function memberConnection(state?: ConnectionState | null): {
  label: string;
  connected: boolean;
  action: string;
} {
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

/** Render only known failure codes, never text returned by a provider. */
export function signInFailure(hashParams: URLSearchParams): string {
  const stage = hashParams.get('stage');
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
  return (
    (stage === 'discovery' && discovery.get(hashParams.get('reason') || '')) ||
    (stage &&
      Object.prototype.hasOwnProperty.call(messages, stage) &&
      messages[stage]) ||
    'Start sign-in again from the server.'
  );
}
