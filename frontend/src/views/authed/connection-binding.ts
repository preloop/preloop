import { request } from '../../components/tool-directory';
import { connectionsPath } from './agent-collection';
import type { Connection } from './connections-view';

/** Reopen the precise directory row. The directory checks current management. */
export function assignmentHref(id: string, server: string): string {
  return (
    '/console/agents/connections?' +
    new URLSearchParams({ identify: id, assign: server })
  );
}

/** An administrator may see the binding without access to the owner's key detail. */
export async function managedConnection(
  id: string,
  signal?: AbortSignal
): Promise<Connection | undefined> {
  const path =
    connectionsPath +
    '?' +
    new URLSearchParams({
      identify: id,
      kind: 'key',
      state: 'active',
      limit: '1',
    });
  const options = { cache: 'no-store' as const, signal };
  const [page, count] = await Promise.all([
    request<{ items: Connection[] }>(path, options),
    request<{ can_manage: boolean }>(path + '&count=true', options),
  ]);
  const row = page.items[0];
  return count.can_manage === true &&
    row?.id === id &&
    row.kind === 'key' &&
    row.state === 'active'
    ? row
    : undefined;
}

export async function sameBinding(
  row: Connection,
  signal: AbortSignal
): Promise<boolean> {
  const current = await managedConnection(row.id, signal);
  return (
    !!current &&
    current.agent_id === row.agent_id &&
    current.user_id === row.user_id &&
    current.tool_set_id === row.tool_set_id
  );
}
