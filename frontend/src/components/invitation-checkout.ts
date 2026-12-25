import {
  getUserProfile,
  hasPermission,
  onApiCachesInvalidated,
  startCheckout,
  type UserProfile,
} from '../api';

import {
  sameInvitationAccess,
  sessionOwner,
} from '../controllers/invitation-session';
import { currentConsoleSession } from '../console-session';
import { isNewConsole } from '../utils/console-preferences';
import type { RoleChoice } from './invite-person';

const STORAGE_KEY = 'invitationCheckout';
export type InvitePage = 'users' | 'invitations';

interface ReviewedAccess {
  role: RoleChoice;
  toolSet: string;
  workflowId: string;
  remaining?: string[];
}

interface Draft {
  person?: ReviewedAccess;
  emails: string;
  roleIds: string[];
  teamIds: string[];
}

export type ReviewedDraft = Draft & { person: ReviewedAccess };

/** A hidden route or a dialog behind an inert ancestor cannot own a return. */
export function activeInviteHost(element: HTMLElement): boolean {
  if (
    !element.isConnected ||
    !element.checkVisibility({ visibilityProperty: true })
  )
    return false;
  let node: HTMLElement | null = element;
  while (node) {
    if (
      node.hidden ||
      node.inert ||
      node.getAttribute('aria-hidden') === 'true'
    )
      return false;
    const root = node.getRootNode();
    node =
      node.parentElement ??
      (root instanceof ShadowRoot ? (root.host as HTMLElement) : null);
  }
  return true;
}

function returnPath(page: InvitePage): string {
  return '/console/settings/' + page + '?invite=resume';
}

function returning(page: InvitePage): boolean {
  const path = location.pathname + location.search;
  const canonical =
    page === 'users' ? '/console/people' : '/console/people/invitations';
  return [
    returnPath(page),
    returnPath(page) + '&classic=1',
    canonical + '?invite=resume',
    canonical + '?invite=resume&classic=1',
  ].includes(path);
}

/** A revoked return must not become usable again on a later grant. */
export function discardInviteDraft(page: InvitePage): void {
  if (!returning(page)) return;
  sessionStorage.removeItem(STORAGE_KEY);
  const url = new URL(location.href);
  url.searchParams.delete('invite');
  history.replaceState(history.state, '', url);
}

/** Match the active console scope, membership and grant snapshot. */
export function canInvite(
  profile: UserProfile,
  owner: UserProfile = profile,
  page?: InvitePage
): boolean {
  const scope = sessionOwner();
  return (
    !!profile?.id &&
    !!profile.account_id &&
    (!scope ||
      (scope.account_id === profile.account_id &&
        scope.id === profile.id &&
        scope.person_id === (profile.person_id || profile.id))) &&
    !profile.enroll_only &&
    sameInvitationAccess(owner, profile) &&
    hasPermission(profile.permissions, 'invite_users') &&
    (page !== 'users' || hasPermission(profile.permissions, 'view_users'))
  );
}

/** Keep addresses out of checkout URLs and discard the draft on a refusal. */
export async function startTeamTrial(
  draft: Draft,
  owner: UserProfile | undefined,
  current: () => boolean,
  verifySession: () => Promise<boolean>,
  source?: InvitePage
): Promise<string | null> {
  const before = sessionStorage.getItem(STORAGE_KEY);
  const profile = await getUserProfile();
  if (
    !(await verifySession()) ||
    !current() ||
    sessionStorage.getItem(STORAGE_KEY) !== before
  )
    return null;
  if (
    !canInvite(profile, owner, source) ||
    (draft.teamIds.length && !hasPermission(profile.permissions, 'view_teams'))
  )
    return 'Invitation access changed. Reopen Invitations to continue.';
  const { id, account_id, permissions } = profile;
  if (
    !hasPermission(permissions, 'manage_billing') ||
    !hasPermission(currentConsoleSession()?.permissions, 'manage_billing')
  )
    return 'Ask the account owner to start a Team trial.';
  const scope = sessionOwner();
  if (scope && !sameInvitationAccess(scope, profile))
    return 'Invitation access changed. Reopen Invitations to continue.';
  const page = hasPermission(permissions, 'view_users')
    ? 'users'
    : 'invitations';
  const raw = JSON.stringify({
    ...draft,
    id,
    account_id,
    person_id: profile.person_id,
    created: Date.now(),
  });
  sessionStorage.setItem(STORAGE_KEY, raw);
  let redirected = false;
  try {
    const outcome = await startCheckout(
      'team',
      'month',
      returnPath(page) + (!draft.person && isNewConsole() ? '&classic=1' : ''),
      () => current() && sessionStorage.getItem(STORAGE_KEY) === raw,
      verifySession
    );
    redirected = outcome?.action === 'redirect' && !!outcome.url;
    return redirected ? null : (outcome?.message ?? null);
  } finally {
    if (!redirected && sessionStorage.getItem(STORAGE_KEY) === raw)
      sessionStorage.removeItem(STORAGE_KEY);
  }
}

function ids(value: unknown): value is string[] {
  return (
    Array.isArray(value) &&
    value.every((id) => typeof id === 'string' && id.trim().length > 0)
  );
}

/** Resume once in the same tab, account and membership. Never send on return. */
export async function takeInviteDraft(
  page: InvitePage = 'users',
  current: () => boolean = () => true,
  reviewed = false,
  verified?: (profile: UserProfile) => void
): Promise<Draft | null> {
  if (!returning(page) || !current()) return null;
  const url = location.href;
  const raw = sessionStorage.getItem(STORAGE_KEY);
  if (!raw) return null;
  // Keep the draft and return URL retryable if the profile is unavailable.
  // A pre-renewal read may still resolve with the old profile. Only the
  // latest read can consume this exact return, including its expiry check.
  let renewed = false;
  const unsubscribe = onApiCachesInvalidated((reason) => {
    renewed = reason === 'refresh';
  });
  let profile: UserProfile;
  try {
    do {
      renewed = false;
      profile = await getUserProfile();
    } while (
      renewed &&
      current() &&
      returning(page) &&
      sessionStorage.getItem(STORAGE_KEY) === raw
    );
  } finally {
    unsubscribe();
  }
  if (
    !profile?.id ||
    !profile.account_id ||
    !current() ||
    location.href !== url ||
    sessionStorage.getItem(STORAGE_KEY) !== raw
  )
    return null;
  let draft: Draft & {
    id: string;
    account_id: string;
    person_id?: string;
    created: number;
  };
  try {
    draft = JSON.parse(raw);
  } catch {
    discardInviteDraft(page);
    return null;
  }
  const access = draft?.person;
  const scope = sessionOwner();
  if (
    !canInvite(profile, profile, page) ||
    (scope && !sameInvitationAccess(scope, profile)) ||
    draft?.id !== profile.id ||
    draft.account_id !== profile.account_id ||
    (draft.person_id ?? draft.id) !== (profile.person_id ?? profile.id) ||
    typeof draft.created !== 'number' ||
    draft.created > Date.now() ||
    Date.now() - draft.created >= 60 * 60 * 1000 ||
    typeof draft.emails !== 'string' ||
    !ids(draft.roleIds) ||
    !ids(draft.teamIds) ||
    (access !== undefined &&
      (!access ||
        !['admin', 'developer', 'member', 'approver', 'viewer'].includes(
          access.role
        ) ||
        typeof access.toolSet !== 'string' ||
        typeof access.workflowId !== 'string' ||
        (access.remaining !== undefined &&
          (!hasPermission(profile.permissions, 'view_users') ||
            !ids(access.remaining) ||
            access.remaining.length >= 50)) ||
        !validRecipients([draft.emails, ...(access.remaining ?? [])])))
  ) {
    discardInviteDraft(page);
    return null;
  }
  // Only a fixed checkout marker can open an editor. Leave unrelated anchors alone.
  if (location.hash || reviewed !== !!access) return null;
  discardInviteDraft(page);
  verified?.(profile);
  return draft;
}

function validRecipients(emails: string[]): boolean {
  return (
    emails.every((email) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) &&
    new Set(emails.map((email) => email.toLowerCase())).size === emails.length
  );
}
