import { getUserProfile, startCheckout } from '../api';

const STORAGE_KEY = 'invitationCheckout';
const RETURN_TO = '/console/settings/users?invite=resume';

interface Draft {
  emails: string;
  roleIds: string[];
  teamIds: string[];
}

/** Keep addresses out of checkout URLs and discard the draft on a refusal. */
export async function startTeamTrial(draft: Draft): Promise<string | null> {
  const { id, account_id } = await getUserProfile();
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ ...draft, id, account_id, created: Date.now() })
  );
  let redirected = false;
  try {
    const outcome = await startCheckout('team', 'month', RETURN_TO);
    redirected = outcome?.action === 'redirect';
    return redirected ? null : (outcome?.message ?? null);
  } finally {
    if (!redirected) sessionStorage.removeItem(STORAGE_KEY);
  }
}

/** Resume once in the same tab, account and membership. Never send on return. */
export async function takeInviteDraft(): Promise<Draft | null> {
  if (location.pathname + location.search !== RETURN_TO) return null;
  history.replaceState(history.state, '', location.pathname);
  const raw = sessionStorage.getItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
  if (!raw) return null;
  const draft = JSON.parse(raw);
  const { id, account_id } = await getUserProfile();
  if (
    !id ||
    !account_id ||
    draft.id !== id ||
    draft.account_id !== account_id ||
    !(Date.now() - draft.created < 60 * 60 * 1000) ||
    typeof draft.emails !== 'string' ||
    !Array.isArray(draft.roleIds) ||
    !Array.isArray(draft.teamIds)
  )
    return null;
  return draft;
}
