import { fetchWithAuth, getUserProfile, onApiCachesInvalidated } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { isSelfHosted } from '../brand-config';
import type { ConsoleReadCache } from '../console-read-cache';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../console-session';
import { getConsoleReaderIdentity } from './console-auth-identity';

// Only the registration tab can offer setup. Never persist a login or infer
// a first owner from an empty Home on a subsequent sign-in.
interface Signup {
  reader: string;
  cache?: ConsoleReadCache;
  visitedModels: boolean;
}

let signup: Signup | null = null;

export function beginOwnerSetup(): void {
  const reader = getConsoleReaderIdentity();
  signup = reader && isSelfHosted() ? { reader, visitedModels: false } : null;
}

export function forgetOwnerSetup(): void {
  signup = null;
}

onApiCachesInvalidated((reason) => {
  if (reason !== 'refresh') forgetOwnerSetup();
});

export function visitSetupModels(): void {
  if (signup && signup.cache === currentConsoleSession()?.cache)
    signup.visitedModels = true;
}

export type OwnerStep = 'models' | 'access';

/** Recheck the account default on return from Models. Never enable the agent. */
export async function readOwnerSetup(
  signal: AbortSignal
): Promise<OwnerStep | null> {
  const start = signup;
  const session = currentConsoleSession();
  if (!start || !session?.enabled || !session.agentOffered) return null;
  const { cache } = session;
  const current = (): boolean =>
    !signal.aborted &&
    signup === start &&
    start.reader === getConsoleReaderIdentity() &&
    currentConsoleSession()?.cache === cache &&
    !cache.disposed;
  if (!current()) return null;
  const profile = await getUserProfile();
  if (!current() || !profile.is_account_owner || !matchesConsoleReader(profile))
    return null;
  if (!start.cache) {
    start.cache = cache;
    cache.onDispose(() => {
      if (signup === start) forgetOwnerSetup();
    });
  }
  const response = await fetchWithAuth(REST_API_PREFIX + '/agent/eligibility', {
    signal,
    cache: 'no-store',
    passive: true,
  });
  if (!response.ok) return null;
  const access = await response.json();
  if (
    !current() ||
    !matchesConsoleReader(profile) ||
    access.enabled !== false ||
    access.available !== false ||
    access.reason !== 'account_off' ||
    access.can_manage !== true ||
    access.can_choose_model !== true ||
    access.can_view === false ||
    access.rollout === false ||
    access.instance_enabled === false
  )
    return null;
  if (access.model_status === 'missing') return 'models';
  return start.visitedModels &&
    access.model_status === 'ready' &&
    access.model_source === 'own'
    ? 'access'
    : null;
}
