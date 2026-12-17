import {
  getUserProfile,
  hasPermission,
  startCheckout,
  type UserProfile,
} from '../api';

const STORAGE_KEY = 'invitationCheckout';
export type InvitePage = 'users' | 'invitations';

interface Draft {
  emails: string;
  roleIds: string[];
  teamIds: string[];
}

function returnPath(page: InvitePage): string {
  return '/console/settings/' + page + '?invite=resume';
}

function returning(page: InvitePage): boolean {
  return location.pathname + location.search === returnPath(page);
}

/** A revoked return must not become usable again on a later grant. */
export function discardInviteDraft(page: InvitePage): void {
  if (!returning(page)) return;
  sessionStorage.removeItem(STORAGE_KEY);
  history.replaceState(history.state, '', location.pathname + location.hash);
}

/** Compare the membership that opened the editor with the current profile. */
export function canInvite(
  profile: UserProfile,
  owner: UserProfile = profile
): boolean {
  return (
    !!profile &&
    !profile.enroll_only &&
    profile.id === owner.id &&
    profile.account_id === owner.account_id &&
    hasPermission(profile.permissions, 'invite_users')
  );
}

/** Keep addresses out of checkout URLs and discard the draft on a refusal. */
export async function startTeamTrial(
  draft: Draft,
  owner: UserProfile,
  current: () => boolean
): Promise<string | null> {
  const profile = await getUserProfile();
  if (!current()) return null;
  if (!canInvite(profile, owner) || !profile.id || !profile.account_id)
    return 'Invitation access changed. Reopen Invitations to continue.';
  const { id, account_id, permissions } = profile;
  const page = hasPermission(permissions, 'view_users')
    ? 'users'
    : 'invitations';
  const raw = JSON.stringify({ ...draft, id, account_id, created: Date.now() });
  sessionStorage.setItem(STORAGE_KEY, raw);
  let redirected = false;
  try {
    const outcome = await startCheckout(
      'team',
      'month',
      returnPath(page),
      () => current() && sessionStorage.getItem(STORAGE_KEY) === raw
    );
    redirected = outcome?.action === 'redirect';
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
  current: () => boolean = () => true
): Promise<Draft | null> {
  if (!returning(page)) return null;
  const raw = sessionStorage.getItem(STORAGE_KEY);
  if (!raw) return null;
  // Keep the draft and return URL retryable if the profile is unavailable.
  const profile = await getUserProfile();
  if (
    !profile?.id ||
    !profile.account_id ||
    !current() ||
    !returning(page) ||
    sessionStorage.getItem(STORAGE_KEY) !== raw
  )
    return null;
  discardInviteDraft(page);
  let draft: Draft & { id: string; account_id: string; created: number };
  try {
    draft = JSON.parse(raw);
  } catch {
    return null;
  }
  if (
    !canInvite(profile) ||
    (page === 'users' && !hasPermission(profile.permissions, 'view_users')) ||
    draft?.id !== profile.id ||
    draft.account_id !== profile.account_id ||
    typeof draft.created !== 'number' ||
    draft.created > Date.now() ||
    Date.now() - draft.created >= 60 * 60 * 1000 ||
    typeof draft.emails !== 'string' ||
    !ids(draft.roleIds) ||
    !ids(draft.teamIds)
  )
    return null;
  return draft;
}
