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
  return server.last_error || 'Sign-in not completed.';
}
