/**
 * Whether a replaced console session still belongs to the same reader.
 *
 * A navigation revision replaces the session cache of a page that stays
 * mounted. The page may carry on only after the shell accepted the same
 * person in the same account again, and only with a fresh read.
 */
import {
  currentUserProfile,
  hasConsoleIdentity,
  type UserProfile,
} from '../api';
import { sameScope, type ConsoleReadCache } from '../console-read-cache';
import {
  currentConsoleSession,
  hasCurrentConsoleLogin,
  matchesConsoleReader,
} from '../console-session';
import { getConsoleReaderIdentity } from './console-auth-identity';
import { getConsolePreferences, isNewConsole } from './console-preferences';

/** A completed check belongs only to the reader and cache the shell accepted. */
export function acceptedReader(
  cache: ConsoleReadCache,
  login: string | null
): UserProfile | null {
  const session = currentConsoleSession();
  const profile = currentUserProfile();
  const preferences = getConsolePreferences();
  return session?.enabled &&
    isNewConsole() &&
    session.cache === cache &&
    preferences.scope &&
    cache.scope.scope ===
      preferences.scope + (preferences.impersonating ? ':as' : '') &&
    login === getConsoleReaderIdentity() &&
    hasCurrentConsoleLogin() &&
    hasConsoleIdentity(profile) &&
    matchesConsoleReader(profile) &&
    session.permissions === profile.permissions
    ? profile
    : null;
}

/** Same person, account and scope. Only the access revision may differ. */
export function sameReader(
  before: ConsoleReadCache,
  next: ConsoleReadCache
): boolean {
  return sameScope(before.scope, {
    ...next.scope,
    accessRevision: before.scope.accessRevision,
  });
}
