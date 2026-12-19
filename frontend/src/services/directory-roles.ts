import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { RoleListResponse } from '../types';
import { accessRead } from './people-access';

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

/** Keep the installed catalogue's visibility, permissions and descriptions.
 * Check legacy origin flags only by stored ID, never by display name.
 */
export async function directoryRoles(
  signal?: AbortSignal,
  read = accessRead
): Promise<RoleListResponse> {
  const session = currentConsoleSession();
  const catalogue = await read<RoleListResponse>('/roles', signal);
  if (
    !session?.enabled ||
    !hasPermission(session.permissions, 'view_users') ||
    !catalogue.roles.some((role) => role.is_system_role !== true)
  )
    return catalogue;
  const ids = catalogue.roles
    .map((role) => role.id)
    .filter((id) => uuid.test(id));
  const origins = new Map<string, boolean>();
  for (let i = 0; i < ids.length; i += 50) {
    signal?.throwIfAborted();
    if (session.cache.disposed)
      throw new DOMException('Scope changed', 'AbortError');
    const query = new URLSearchParams({ limit: '1' });
    for (const id of ids.slice(i, i + 50)) query.append('role_origin', id);
    const { role_origins } = await read<{
      role_origins?: Record<string, boolean> | null;
    }>('/people?' + query, signal);
    // Older servers only return the People page.
    if (!role_origins) return catalogue;
    for (const [id, value] of Object.entries(role_origins)) {
      if (typeof value === 'boolean') origins.set(id, value);
    }
  }
  return {
    ...catalogue,
    roles: catalogue.roles.map((role) => {
      const verified = origins.get(role.id.toLowerCase());
      return verified === undefined
        ? role
        : { ...role, is_system_role: verified };
    }),
  };
}
