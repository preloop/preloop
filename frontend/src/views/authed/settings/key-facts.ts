import { getApiKey } from '../../../api';
import type { ApiKey } from '../../../types';

/** Old key records can have device credentials in structured scope entries. */
export function keyFacts(row: ApiKey): ApiKey {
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
  const scopes = row.scopes?.filter((scope) =>
    ['mcp:read', 'mcp:write'].includes(scope)
  );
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
  };
}

export async function readKeyFacts(id: string): Promise<ApiKey> {
  const row = await getApiKey(id);
  if (row.id !== id) throw Error('The key is unavailable.');
  return keyFacts(row);
}
