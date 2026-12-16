import { getApiKey } from '../../../api';
import type { ApiKey } from '../../../types';

type KeyFacts = ApiKey & { canCallTools: boolean };

/** Mirror the MCP write scope for display before dropping private metadata. */
function allowsToolCalls(scopes: unknown): boolean {
  if (scopes == null) return true;
  if (!Array.isArray(scopes)) return false;
  return (
    scopes.includes('*') ||
    scopes.includes('mcp:write') ||
    scopes.every(
      (scope) =>
        scope !== null &&
        typeof scope === 'object' &&
        Object.keys(scope).length === 1 &&
        Object.prototype.hasOwnProperty.call(scope, 'device_token')
    )
  );
}

/** Old key records can have device credentials in structured scope entries. */
export function keyFacts(row: ApiKey): KeyFacts {
  const {
    id,
    name,
    created_at,
    last_used_at,
    expires_at,
    managed_agent_id,
    tool_set_id,
    last_activity_at,
    activity_status,
    recent_model_calls,
    recent_tool_calls,
  } = row;
  const scopes = Array.isArray(row.scopes)
    ? row.scopes.filter((scope) => ['mcp:read', 'mcp:write'].includes(scope))
    : undefined;
  return {
    id,
    name,
    created_at,
    last_used_at,
    expires_at,
    managed_agent_id,
    tool_set_id,
    last_activity_at,
    activity_status,
    recent_model_calls,
    recent_tool_calls,
    scopes,
    canCallTools: allowsToolCalls(row.scopes),
  };
}

export async function readKeyFacts(id: string): Promise<KeyFacts> {
  const row = await getApiKey(id);
  if (row.id !== id) throw Error('The key is unavailable.');
  return keyFacts(row);
}
