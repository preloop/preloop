import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';

export interface SetMember {
  mcp_server_id: string | null;
  tool_name: string | null;
}

export interface SetInput {
  name: string;
  slug: string;
  description: string;
  enabled: boolean;
  include_builtins: boolean;
  members: SetMember[];
}

export interface ToolSet extends SetInput {
  id: string;
  bound_callers: string[];
}

export function toolSetRequest<T>(): Promise<T>;
export function toolSetRequest(
  path: string,
  method: string,
  body?: unknown
): Promise<void>;
export async function toolSetRequest(
  path = '',
  method = 'GET',
  body?: unknown
): Promise<unknown> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/tool-sets' + path, {
    method,
    headers:
      body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw new Error(
      typeof detail === 'string' ? detail : 'Could not update tool sets.'
    );
  }
  return response.status === 204 ? undefined : response.json();
}
