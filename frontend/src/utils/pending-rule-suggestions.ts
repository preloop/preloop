/**
 * A server added through an OAuth sign-in, waiting for its suggested rules.
 *
 * Adding an OAuth server leaves the page for the provider's consent screen,
 * and the server's tools are only known after that. The server id waits here
 * (this tab only); the Tools page offers the suggested rules once it sees
 * the server connected.
 */

const KEY = 'preloop.pendingRuleSuggestions';

/** Remember to offer suggested rules for `serverId` after sign-in. */
export function rememberRuleSuggestions(serverId: string): void {
  try {
    sessionStorage.setItem(KEY, serverId);
  } catch {
    // Storage can be unavailable (private mode); the rules are then offered
    // from the server's "Suggest rules" action.
  }
}

/** The server id waiting for suggested rules, without forgetting it. */
export function pendingRuleSuggestions(): string | null {
  try {
    return sessionStorage.getItem(KEY);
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
