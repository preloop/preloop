import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import { getNavigation } from '../../utils/console-preferences';

/** Keep the directory, its loading state and the team list on the same tabs. */
export function peopleTabs(
  permissions: string[] | null,
  access = currentConsoleSession()?.peopleAccess ??
    hasPermission(permissions, 'manage_account'),
  mask = getNavigation()
): { label: string; href: string }[] {
  const allowed = (key: string, permission: string): boolean =>
    hasPermission(permissions, permission) &&
    (!mask || !!mask.children.people?.includes(key));
  return [
    ...(allowed('members', 'view_users')
      ? [{ label: 'Members', href: '/console/people' }]
      : []),
    ...(allowed('teams', 'view_teams')
      ? [{ label: 'Teams', href: '/console/people/teams' }]
      : []),
    ...(allowed('roles', 'view_users')
      ? [{ label: 'Roles', href: '/console/people/roles' }]
      : []),
    ...(access && (!mask || mask.children.people?.includes('grants'))
      ? [{ label: 'Access', href: '/console/people/access' }]
      : []),
  ];
}

export function peopleShape(
  permissions: string[] | null,
  pending = false
): ConsoleRouteShape {
  return {
    heading: pending ? 'Pending invitations' : 'People',
    current: 'Members',
    state: pending
      ? 'These people have yet to accept their invitations.'
      : hasPermission(permissions, 'invite_users') ||
          hasPermission(permissions, 'manage_users')
        ? 'Manage members and invitations together.'
        : 'Find people in this account.',
    action: hasPermission(permissions, 'invite_users')
      ? {
          label: 'Invite a person',
          href: hasPermission(permissions, 'view_users')
            ? '/console/people?dialog=invite'
            : '/console/people/invitations?dialog=invite',
        }
      : undefined,
    more: [
      ...(hasPermission(permissions, 'invite_users') &&
      hasPermission(permissions, 'view_users')
        ? [
            {
              label: 'Invite several people',
              href: '/console/people?dialog=invite-several',
            },
          ]
        : []),
      ...(hasPermission(permissions, 'manage_users')
        ? [
            {
              label: 'Create a member account',
              href: '/console/people?dialog=create',
            },
          ]
        : []),
      ...(pending
        ? [{ label: 'All people', href: '/console/people' }]
        : [
            {
              label: 'Pending invitations',
              href: '/console/people/invitations',
            },
          ]),
      { label: 'Invitation history', href: '/console/people?state=history' },
      ...(hasPermission(permissions, 'manage_account')
        ? [
            {
              label: 'Single sign-on',
              href: '/console/settings/account?tab=sso',
            },
          ]
        : []),
    ],
    tabs: peopleTabs(permissions),
    filters: ['Search people', 'All states'],
    columns: [
      { label: 'Person' },
      { label: 'State' },
      { label: 'Role', wrap: true },
      { label: 'Sign-in', wrap: true },
      { label: 'Last login', wrap: true },
      { label: 'Tool set' },
      { label: 'Team' },
    ],
    noun: 'people',
  };
}

export function rolesShape(
  permissions: string[] | null,
  enforced: boolean
): ConsoleRouteShape {
  return {
    heading: 'Roles',
    state: 'Compare roles and the access each one grants.',
    action:
      enforced && hasPermission(permissions, 'assign_roles')
        ? { label: 'Assign role', href: '/console/people/roles?dialog=assign' }
        : undefined,
    tabs: peopleTabs(permissions),
    filters: ['Search roles'],
    columns: [
      { label: 'Role' },
      { label: 'Scope' },
      { label: 'Meaning', wrap: true },
      { label: 'Label' },
    ],
    noun: 'roles',
  };
}
