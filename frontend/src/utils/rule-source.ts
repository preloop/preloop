import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { Tool } from '../components/tool-card';
import { withoutApprovalMetadata } from './approval-identity';

/** Resolve the exact activity entry again on reload, even after it leaves the recent sample. */
export async function activityCall(
  id: string,
  tools: Tool[]
): Promise<{
  tool: Tool;
  args: Record<string, unknown>;
}> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/audit-logs/${encodeURIComponent(id)}`
  );
  if (!response.ok) throw new Error('The activity entry is unavailable.');
  const event = await response.json();
  const details = event.details || {};
  const args = details.tool_args ?? details.arguments;
  if (
    event.id !== id ||
    event.action !== 'tool_call' ||
    !args ||
    typeof args !== 'object' ||
    Array.isArray(args) ||
    args._preloop_reference ||
    '_preloop_sealed_args' in args ||
    '_preloop_policy_held_args' in args ||
    /\[REDACTED:|\*\*\*REDACTED\*\*\*/.test(JSON.stringify(args))
  ) {
    throw new Error('The original arguments are unavailable.');
  }
  const server =
    details.server_name || details.tool_server || details.mcp_server_name;
  const matches = tools.filter(
    (t) =>
      t.name === (details.tool_name || event.resource_id) &&
      (!details.tool_configuration_id ||
        t.config_id === details.tool_configuration_id) &&
      (!details.mcp_server_id || t.source_id === details.mcp_server_id) &&
      (!server || t.source_name === server)
  );
  if (matches.length !== 1)
    throw new Error('The original tool is unavailable or ambiguous.');
  return { tool: matches[0], args: withoutApprovalMetadata(args) };
}

/** Only a step change may reuse the in-memory draft. */
export function journeyId(params: URLSearchParams): string {
  const identity = new URLSearchParams(params);
  identity.delete('step');
  identity.sort();
  return identity.toString();
}
