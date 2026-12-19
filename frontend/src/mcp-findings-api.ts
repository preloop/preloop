import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth, getFeatures } from './api';
import { hasPermission, type UserPermissions } from './permissions';

/** Metadata only. Registry names, URLs and tool payloads never cross this API. */
export interface MCPFinding {
  id: string;
  server_id: string;
  registry_revision: string;
  evidence_class: 'configured_route' | 'observed_call';
  source: 'account_registry' | 'preloop_mcp_dispatch';
  approval_state: 'approved' | 'unknown' | 'unapproved';
  state: 'open' | 'resolved' | 'ignored';
  first_seen_at: string;
  last_seen_at: string;
  ignored_until: string | null;
  agent_id: string | null;
  person_id: string | null;
  limitation: string;
}

type FindingsResult =
  | { status: 'ready'; items: MCPFinding[]; limit: number; truncated: boolean }
  | { status: 'unavailable' | 'forbidden' | 'failed' };

/** Keep the optional inventory read separate from routed queue totals. */
async function readFindings(signal?: AbortSignal): Promise<FindingsResult> {
  try {
    const features = await getFeatures();
    if (signal?.aborted || features?.features?.mcp_findings !== true)
      return { status: 'unavailable' };
    const response = await fetchWithAuth(REST_API_PREFIX + '/mcp-findings', {
      passive: true,
      signal,
    });
    if ([401, 403].includes(response.status)) return { status: 'forbidden' };
    if ([402, 404, 405].includes(response.status))
      return { status: 'unavailable' };
    if (!response.ok) return { status: 'failed' };
    const body = await response.json();
    if (!Array.isArray(body?.items)) return { status: 'failed' };
    const limit =
      Number.isSafeInteger(body.limit) && body.limit > 0 ? body.limit : 500;
    return {
      status: 'ready',
      items: body.items,
      limit,
      truncated: body.possibly_truncated === true || body.items.length >= limit,
    };
  } catch {
    return { status: 'failed' };
  }
}

/** Classic Attention treats a missing optional source as an empty list. */
export async function loadMCPFindings(
  signal?: AbortSignal
): Promise<MCPFinding[]> {
  const result = await readFindings(signal);
  return result.status === 'ready' ? result.items : [];
}

export type LinkedFinding =
  | {
      status: 'ready';
      finding?: MCPFinding;
      truncated: boolean;
      limit: number;
      empty: boolean;
    }
  | { status: 'unavailable' | 'forbidden' | 'failed' };

/** Only the exact report target can leave the bounded, caller-scoped read. */
export async function readLinkedFinding(
  id: string,
  permissions: UserPermissions,
  signal: AbortSignal
): Promise<LinkedFinding> {
  if (
    permissions === undefined ||
    !hasPermission(permissions, 'view_mcp_findings')
  )
    return { status: 'forbidden' };
  const result = await readFindings(signal);
  if (result.status !== 'ready') return result;
  const { items, truncated, limit } = result;
  const finding = items.find((item) => item?.id === id);
  return { status: 'ready', finding, truncated, limit, empty: !items.length };
}

export async function decideMCPFinding(
  id: string,
  action: 'approve' | 'ignore',
  signal?: AbortSignal
): Promise<void> {
  const body =
    action === 'approve'
      ? { scope: 'account_registry_revision' }
      : {
          scope: 'finding',
          expires_at: new Date(Date.now() + 7 * 86400000).toISOString(),
        };
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-findings/${encodeURIComponent(id)}/${action}`,
    {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok)
    throw new Error('Could not save the MCP inventory decision');
}
