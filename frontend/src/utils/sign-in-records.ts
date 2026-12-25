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

/** The nearest shown record of the same sign-in, looking back a few seconds. */
function twinOf(
  row: SignInRecord,
  shown: readonly SignInRecord[],
  second: ReadonlyMap<string, string>
): number {
  if (row.action !== 'user.login' && !EVENTS.has(row.action)) return -1;
  const time = Date.parse(row.timestamp);
  for (let i = shown.length - 1; i >= 0; i--) {
    if (Math.abs(Date.parse(shown[i].timestamp) - time) > TOGETHER_MS) break;
    if (!second.has(shown[i].id) && sameSignIn(shown[i], row)) return i;
  }
  return -1;
}

/**
 * Fold the two records of one sign-in, also with other events between them.
 *
 * @param rows Events in list order, all loaded pages together.
 * @returns The rows to show, and the second record's id by shown id.
 */
export function foldSignIns<T extends SignInRecord>(
  rows: readonly T[]
): { rows: T[]; second: Map<string, string> } {
  const shown: T[] = [];
  const second = new Map<string, string>();
  for (const row of rows) {
    const at = twinOf(row, shown, second);
    if (at < 0) shown.push(row);
    else if (shown[at].action === 'user.login') {
      // The security event says how they signed in, so it is the one shown.
      const [other] = shown.splice(at, 1);
      shown.push(row);
      second.set(row.id, other.id);
    } else second.set(shown[at].id, row.id);
  }
  return { rows: shown, second };
}
