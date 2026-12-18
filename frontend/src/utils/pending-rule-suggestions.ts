import { tokenSubject } from '../api';
import { currentConsoleSession } from '../console-session';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from './console-auth-identity';

const KEY = 'preloop.pendingRuleSuggestions';
// The sign-in transaction lasts ten minutes. Allow time for exchange and scan.
const RETURN_WINDOW_MS = 11 * 60 * 1000;

interface PendingReview {
  serverId: string;
  scope: string | null;
  createdAt: number;
}

/** Bind the choice to the resolved membership, never to a stored credential. */
function reviewScope(): string | null {
  const session = currentConsoleSession();
  if (!session) return null;
  const { scope, person, effectivePerson, account } = session.cache.scope;
  const token = localStorage.getItem('accessToken');
  const subject = tokenSubject(token);
  if (!scope || !person || !account || !subject || subject !== effectivePerson)
    return null;
  const identity = getConsoleAuthIdentity(token);
  if (
    identity !== JSON.stringify([subject, account]) &&
    identity !== JSON.stringify([subject, null])
  )
    return null;
  return JSON.stringify([session.cache.scope, getConsoleReaderIdentity()]);
}

/** A new OAuth server leaves this tab before its inventory is available. */
export function rememberRuleSuggestions(serverId: string): void {
  try {
    const scope = reviewScope();
    if (currentConsoleSession() && !scope) return clearRuleSuggestions();
    sessionStorage.setItem(
      KEY,
      JSON.stringify({ serverId, scope, createdAt: Date.now() })
    );
  } catch {
    // Do not leave an older server selected if replacing the marker failed.
    clearRuleSuggestions();
  }
}

/** Claim the marker before any asynchronous frame or inventory reads. */
export function readPendingReview(
  mode: 'peek' | 'take' = 'peek'
): PendingReview | null {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (raw === null) return null;
    if (mode === 'take') sessionStorage.removeItem(KEY);
    const review = JSON.parse(raw);
    if (
      typeof review?.serverId !== 'string' ||
      !review.serverId.trim() ||
      !(review.scope === null || typeof review.scope === 'string') ||
      !Number.isSafeInteger(review.createdAt)
    )
      return null;
    return review;
  } catch {
    return null;
  }
}

/** An unscoped legacy setup can select a service but never open rule review. */
export function pendingRuleSuggestions(
  review = readPendingReview()
): string | null {
  if (!review || (!review.scope && currentConsoleSession())) return null;
  const age = Date.now() - review.createdAt;
  if (age < 0 || age > RETURN_WINDOW_MS) return null;
  try {
    return review.scope === reviewScope() ? review.serverId : null;
  } catch {
    return null;
  }
}

/** Forget the waiting server id. */
export function clearRuleSuggestions(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // Nothing to forget.
  }
}
