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
