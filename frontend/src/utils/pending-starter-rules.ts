/**
 * Starter rules ticked while adding an OAuth server.
 *
 * Adding an OAuth server leaves the page for the provider's consent screen,
 * and the server's tools are only known after that. The ticked rules wait
 * here (this tab only) and are applied when the Tools page sees the server
 * connected.
 */

const KEY = 'preloop.pendingStarterRules';

type Pending = Record<string, string[]>;

function read(): Pending {
  try {
    const value = JSON.parse(sessionStorage.getItem(KEY) || '{}');
    return value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Pending)
      : {};
  } catch {
    return {};
  }
}

function write(pending: Pending): void {
  try {
    if (Object.keys(pending).length === 0) sessionStorage.removeItem(KEY);
    else sessionStorage.setItem(KEY, JSON.stringify(pending));
  } catch {
    // Storage can be unavailable (private mode); the rules are then offered
    // again from the server's "Describe a rule" entry point.
  }
}

/** Remember rule ids to apply once `serverId` is connected. */
export function savePendingStarterRules(serverId: string, ruleIds: string[]) {
  const pending = read();
  if (ruleIds.length) pending[serverId] = ruleIds;
  else delete pending[serverId];
  write(pending);
}

/** Rule ids waiting for each server id. */
export function pendingStarterRules(): Pending {
  return read();
}

/** Forget the waiting rules of one server. */
export function clearPendingStarterRules(serverId: string) {
  const pending = read();
  delete pending[serverId];
  write(pending);
}
