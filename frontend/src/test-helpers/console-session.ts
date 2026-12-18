import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

/** Keep the resolved frame and the preference in sync during scoped UI tests. */
export function startTestSession(
  enabled: boolean,
  member = 'reader',
  account = 'account'
): ConsoleReadCache {
  const cache = new ConsoleReadCache({
    account,
    person: member,
    effectivePerson: member,
    scope: 'account',
    accessRevision: 'initial',
  });
  setNewConsoleForTest(enabled);
  setConsoleSession({ enabled, cache, permissions: null });
  return cache;
}

export function endTestSession(): void {
  setConsoleSession(null);
  resetConsolePreferencesForTest();
}
