import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import { hasPermission } from '../../permissions';

const tabs = [
  { label: 'Members', href: '/console/people' },
  { label: 'Teams', href: '/console/people/teams' },
  { label: 'Roles', href: '/console/people/roles' },
  { label: 'Access', href: '/console/people/access' },
];

export function peopleShape(
  permissions: string[] | null,
  pending = false
): ConsoleRouteShape {
  return {
    heading: pending ? 'Pending invitations' : 'People',
    current: 'Members',
    state: pending
      ? 'These people have yet to accept their invitations.'
      : 'Manage members and invitations together.',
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
      { label: 'Single sign-on', href: '/console/settings/account?tab=sso' },
    ],
    tabs,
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

export function rolesShape(permissions: string[] | null): ConsoleRouteShape {
  return {
    heading: 'Roles',
    state: 'Compare roles and the access each one grants.',
    action: hasPermission(permissions, 'assign_roles')
      ? { label: 'Assign role', href: '/console/people/roles?dialog=assign' }
      : undefined,
    tabs,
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
