import {
  fetchPublic,
  fetchWithAuth,
  hasConsoleIdentity,
  type FeaturesResponse,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import {
  sameInvitationAccess,
  sessionOwner,
} from '../controllers/invitation-session';
import { hasPermission } from '../permissions';
import { getNavigation } from '../utils/console-preferences';
import { memberLimitMessage } from './plan-limit';

export class InviteAccessError extends Error {}

/** The plan, not the person's access, is what refuses the invitation. */
export class PlanLimitError extends InviteAccessError {}

const DENIED =
  'You cannot send an invitation here. An account admin can review your access.';

export const ACCESS_UNAVAILABLE =
  'Could not verify invitation access. Check again before continuing.';
export const ROLES_UNAVAILABLE =
  'This account requires a role. We could not verify the available roles. Retry or ask an account admin to invite this person.';

export function invitationAllowed(session: ConsoleSession | null): boolean {
  const mask = getNavigation();
  return !!(
    session?.enabled &&
    !session.cache.disposed &&
    (session.permissions === null || Array.isArray(session.permissions)) &&
    hasPermission(session.permissions, 'invite_users') &&
    (!mask ||
      (mask.children.invite?.includes('invite') &&
        mask.children.people?.includes('invitations')))
  );
}

interface InviteAccess {
  rbac: boolean;
  teams: boolean;
  workflows: boolean;
}

/** A confirmation must also bypass the browser cache for the selected grants. */
export async function readInviteOption<T>(
  path: string,
  signal?: AbortSignal
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal,
    cache: 'no-store',
    redirect: 'error',
    passive: true,
  });
  if (!response.ok) {
    const limit =
      response.status === 402 &&
      memberLimitMessage((await response.json().catch(() => null))?.detail);
    if (limit) throw new PlanLimitError(limit);
    throw new InviteAccessError(
      'Could not load available roles and tool sets.'
    );
  }
  return response.json();
}

/** Bind the editor to the active person, account, membership and grants. */
export async function verifyInviter(
  session: ConsoleSession | null,
  signal?: AbortSignal
): Promise<UserProfile> {
  const owner = sessionOwner(session);
  if (
    !owner ||
    !invitationAllowed(session) ||
    !localStorage.getItem('accessToken')
  )
    throw new InviteAccessError(DENIED);
  const identity = await fetchWithAuth(REST_API_PREFIX + '/auth/users/me', {
    signal,
    cache: 'no-store',
    redirect: 'error',
    passive: true,
  });
  signal?.throwIfAborted();
  if (identity.status === 401 || identity.status === 403) {
    session?.cache.dispose();
    throw new InviteAccessError(DENIED);
  }
  if (!identity.ok) throw new InviteAccessError(ACCESS_UNAVAILABLE);
  const profile: UserProfile & { is_active?: boolean } = await identity.json();
  signal?.throwIfAborted();
  const live = currentConsoleSession();
  if (
    !hasConsoleIdentity(profile) ||
    profile.permissions?.some((grant) => typeof grant !== 'string')
  )
    throw new InviteAccessError(ACCESS_UNAVAILABLE);
  if (
    (profile.is_active !== undefined && profile.is_active !== true) ||
    !sameInvitationAccess(owner, profile) ||
    !hasPermission(profile.permissions, 'invite_users')
  ) {
    // A changed identity or grant also retires any directory behind the dialog.
    session?.cache.dispose();
    throw new InviteAccessError(DENIED);
  }
  if (live?.cache !== session?.cache || !invitationAllowed(live))
    throw new InviteAccessError(DENIED);
  return profile;
}

/** Bypass the frame's cached reads on entry and before dispatch. */
export async function readInviteAccess(
  session: ConsoleSession | null,
  signal: AbortSignal,
  several = false
): Promise<InviteAccess> {
  if (several && !hasPermission(session?.permissions, 'view_users'))
    throw new InviteAccessError(DENIED);
  const [flags, profile] = await Promise.all([
    fetchPublic(REST_API_PREFIX + '/features', {
      signal,
      cache: 'no-store',
      redirect: 'error',
    }),
    verifyInviter(session, signal),
  ]);
  if (!flags.ok) throw new InviteAccessError(ACCESS_UNAVAILABLE);
  const { features }: FeaturesResponse = await flags.json();
  signal.throwIfAborted();
  // Match New's Invitations entry. Core omits the optional RBAC plugin flag
  // and explicitly returns null permissions for unrestricted membership.
  if (features?.user_management === false && features.team_management === false)
    throw new InviteAccessError('Invitations are turned off for this account.');
  if (
    (features?.user_management !== true &&
      features?.team_management !== true) ||
    (typeof features.rbac !== 'boolean' &&
      !(features.rbac === undefined && profile.permissions === null)) ||
    (features.rbac === true && profile.permissions === null)
  )
    throw new InviteAccessError(ACCESS_UNAVAILABLE);
  if (features.rbac && !hasPermission(profile.permissions, 'view_users'))
    throw new InviteAccessError(ROLES_UNAVAILABLE);
  return {
    rbac: features.rbac === true,
    teams:
      features.team_management === true &&
      hasPermission(profile.permissions, 'view_teams'),
    workflows: hasPermission(profile.permissions, 'view_approvals'),
  };
}
