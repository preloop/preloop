import { parseUTCDate } from '../../../utils/date';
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

/** A managed runtime principal takes precedence during upstream resolution. */
export function boundAgent(key: ApiKey): string | null {
  if (key.runtime_principal_type !== 'managed_agent')
    return key.managed_agent_id ?? null;
  if (key.managed_agent_id && key.managed_agent_id !== key.runtime_principal_id)
    return '';
  return key.runtime_principal_id ?? '';
}

export function assignableKey(key: ApiKey): boolean {
  return (
    !!key.id &&
    boundAgent(key) !== '' &&
    ('canCallTools' in key
      ? key.canCallTools === true
      : allowsToolCalls(key.scopes)) &&
    !['revoked', 'expired', 'retired', 'inactive'].includes(
      key.activity_status || ''
    ) &&
    (!key.expires_at || parseUTCDate(key.expires_at).getTime() > Date.now())
  );
}

/** Old key records can have device credentials in structured scope entries. */
export function keyFacts(row: ApiKey): KeyFacts {
  const {
    id,
    name,
    key_prefix,
    created_at,
    last_used_at,
    expires_at,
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
    key_prefix,
    created_at,
    last_used_at,
    expires_at,
    managed_agent_id: boundAgent(row),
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
