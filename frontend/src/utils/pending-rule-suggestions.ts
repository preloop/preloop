/**
 * A server added through an OAuth sign-in, waiting for the user to choose tool access.
 *
 * Adding an OAuth server leaves the page for the provider's consent screen,
 * and the server's tools are only known after that. The server id waits here
 * (this tab only); the Tools page asks how tools should be governed once it sees
 * the server connected.
 */

const KEY = 'preloop.pendingRuleSuggestions';

/** Remember to offer the access choice for `serverId` after sign-in. */
export function rememberRuleSuggestions(serverId: string): void {
  try {
    sessionStorage.setItem(KEY, serverId);
  } catch {
    // Storage can be unavailable (private mode); the server row still offers
    // the access choice.
  }
}

/** The server id waiting for the access choice, without forgetting it. */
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
