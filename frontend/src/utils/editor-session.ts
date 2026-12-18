import {
  onApiCachesInvalidated,
  sameTokenMembership,
  tokenSubject,
  type UserProfile,
} from '../api';
import { currentConsoleSession } from '../console-session';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from './console-auth-identity';

export function sameEditorGrants(
  before: UserProfile['permissions'],
  after: UserProfile['permissions']
): boolean {
  const grants = (values: UserProfile['permissions']) =>
    values == null ? null : JSON.stringify([...values].sort());
  return grants(before) === grants(after);
}

export type EditorCheck = Pick<
  EditorSession,
  'current' | 'revision' | 'matches'
>;

/** One mounted review. Only a recognized renewal may advance its token. */
export class EditorSession {
  private token = localStorage.getItem('accessToken');
  private readonly reader = getConsoleReaderIdentity();
  private readonly unsubscribe: () => void;
  private readonly unbind?: () => void;
  private closed = false;
  private pending?: Promise<void>;
  private lifetime = new AbortController();
  revision = 0;

  constructor(
    verify: (session: EditorCheck) => Promise<boolean>,
    retire: () => void,
    private readonly cache = currentConsoleSession()?.cache
  ) {
    const close = (): void => {
      if (this.closed) return;
      this.dispose();
      retire();
    };
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      const next = localStorage.getItem('accessToken');
      if (
        reason !== 'refresh' ||
        !sameTokenMembership(this.token, next) ||
        this.reader !== getConsoleReaderIdentity()
      ) {
        close();
        return;
      }
      this.token = next;
      ++this.revision;
      this.lifetime.abort();
      this.lifetime = new AbortController();
      const { signal } = this.lifetime;
      // The API drops the previous caches after notifying listeners. Start
      // independent authority reads then, outside the interrupted operation.
      this.pending = Promise.resolve().then(async () => {
        if (signal.aborted) return;
        const valid = this.current && (await verify(this).catch(() => false));
        if (!signal.aborted && (!valid || !this.current)) close();
      });
    });
    this.unbind = this.cache?.onDispose(close);
  }

  /** Step-up stores the replacement locally without an auth-change event.
   * The caller still has to recheck the profile and target before retrying. */
  acceptStepUp(): boolean {
    const next = localStorage.getItem('accessToken');
    if (
      this.closed ||
      !sameTokenMembership(this.token, next) ||
      this.reader !== getConsoleReaderIdentity()
    )
      return false;
    this.token = next;
    return true;
  }

  get current(): boolean {
    return (
      !this.closed &&
      !!this.token &&
      this.token === localStorage.getItem('accessToken')
    );
  }

  /** Match the server's membership, including older subject-only sessions. */
  matches(profile: UserProfile): boolean {
    const { id, account_id, person_id, permissions } = profile;
    const valid = (value: string): boolean =>
      typeof value === 'string' && !!value.trim();
    const scope = (this.cache ?? currentConsoleSession()?.cache)?.scope;
    const identity = getConsoleAuthIdentity(this.token);
    return (
      this.current &&
      valid(id) &&
      valid(account_id) &&
      (person_id == null || valid(person_id)) &&
      !profile.enroll_only &&
      (permissions == null ||
        (Array.isArray(permissions) && permissions.every(valid))) &&
      (!scope ||
        (scope.account === account_id &&
          scope.effectivePerson === id &&
          scope.person === (person_id ?? id))) &&
      tokenSubject(this.token) === id &&
      (identity === JSON.stringify([id, account_id]) ||
        identity === JSON.stringify([id, null]))
    );
  }

  /** A superseded response need not arrive before the next check can run. */
  private async untilChange<T>(read: () => Promise<T>): Promise<T | undefined> {
    const { signal } = this.lifetime;
    let stop!: () => void;
    const changed = new Promise<undefined>((resolve) => {
      stop = () => resolve(undefined);
      signal.addEventListener('abort', stop, { once: true });
    });
    try {
      return await Promise.race([changed, read()]);
    } finally {
      signal.removeEventListener('abort', stop);
    }
  }

  async verified(): Promise<boolean> {
    while (this.current && this.pending) {
      const pending = this.pending;
      await this.untilChange(() => pending);
      if (pending === this.pending) break;
    }
    return this.current;
  }

  /** Only repeat interrupted reads. A submitted write must settle once. */
  async read<T>(
    read: (current: () => boolean) => Promise<T>
  ): Promise<T | undefined> {
    while (this.current) {
      const revision = this.revision;
      if (!(await this.verified())) return;
      if (revision !== this.revision) continue;
      const current = () => revision === this.revision && this.current;
      const result = await this.untilChange(() => read(current));
      if (current()) return result;
    }
    return undefined;
  }

  dispose(): void {
    if (this.closed) return;
    this.closed = true;
    this.lifetime.abort();
    this.unbind?.();
    this.unsubscribe();
  }
}
