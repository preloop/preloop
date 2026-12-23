import type { Role } from '../types';

/**
 * A role's display name. Role names are stored lower case with underscores
 * (`team_admin`); people read "Team admin".
 *
 * @param name - The stored role name
 * @returns The name in sentence case, or "Role" when there is none
 */
export function roleLabel(name: string | null | undefined): string {
  const value = String(name || '').trim();
  if (!value) return 'Role';
  return value
    .replace(/_/g, ' ')
    .replace(/^\w/, (character) => character.toUpperCase());
}

const recommended = ['admin', 'executor', 'viewer'];

export function roleTitle(role: Pick<Role, 'name' | 'is_system_role'>): string {
  return role.is_system_role && role.name === 'executor'
    ? 'Member (Executor)'
    : roleLabel(role.name);
}

export function orderedRoles(roles: Role[]): Role[] {
  const rank = (role: Role): number => {
    if (!role.is_system_role) return recommended.length;
    const index = recommended.indexOf(role.name);
    return index < 0 ? recommended.length + 1 : index;
  };
  return [...roles].sort(
    (a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)
  );
}

export function moreRole(role: Role): boolean {
  return role.is_system_role && !recommended.includes(role.name);
}
