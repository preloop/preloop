/**
 * One sign-in writes two records: the account's activity (`user.login`) and
 * the security event (`auth.login.succeeded`). The list shows one line for
 * them and keeps the way to both.
 */
interface SignInRecord {
  id: string;
  action: string;
  user_id?: string | null;
  timestamp: string;
}

const EVENTS = new Set(['auth.login.succeeded', 'sso.login.succeeded']);
/** Both are written by the same request. */
const TOGETHER_MS = 5000;

function sameSignIn(a: SignInRecord, b: SignInRecord): boolean {
  const pair =
    (a.action === 'user.login' && EVENTS.has(b.action)) ||
    (b.action === 'user.login' && EVENTS.has(a.action));
  const apart = Math.abs(Date.parse(a.timestamp) - Date.parse(b.timestamp));
  return pair && !!a.user_id && a.user_id === b.user_id && apart <= TOGETHER_MS;
}

/**
 * Fold neighbouring records of one sign-in.
 *
 * @param rows Events in list order.
 * @returns The rows to show, and the second record's id by shown id.
 */
export function foldSignIns<T extends SignInRecord>(
  rows: readonly T[]
): { rows: T[]; second: Map<string, string> } {
  const shown: T[] = [];
  const second = new Map<string, string>();
  for (const row of rows) {
    const last = shown[shown.length - 1];
    if (last && !second.has(last.id) && sameSignIn(last, row)) {
      // The security event says how they signed in, so it is the one shown.
      const keep = last.action === 'user.login' ? row : last;
      shown[shown.length - 1] = keep;
      second.set(keep.id, keep === row ? last.id : row.id);
    } else shown.push(row);
  }
  return { rows: shown, second };
}
