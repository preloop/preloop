import type { LitElement, ReactiveController } from 'lit';
import {
  getUserProfile,
  onApiCachesInvalidated,
  type UserProfile,
} from '../api';
import { currentConsoleSession, type ConsoleSession } from '../console-session';

type Owner = Pick<
  UserProfile,
  'id' | 'account_id' | 'person_id' | 'permissions' | 'enroll_only'
>;

function grants(profile: Owner): string | null {
  return profile.permissions == null
    ? null
    : JSON.stringify([...profile.permissions].sort());
}

export function sameMembership(before: Owner, after: UserProfile): boolean {
  return (
    !!before.id &&
    !!before.account_id &&
    before.id === after.id &&
    before.account_id === after.account_id &&
    (before.person_id || before.id) === (after.person_id || after.id) &&
    !after.enroll_only
  );
}

export function sessionOwner(
  session: ConsoleSession | null = currentConsoleSession()
): Owner | undefined {
  if (!session) return;
  const { account, effectivePerson, person } = session.cache.scope;
  return {
    id: effectivePerson,
    account_id: account,
    person_id: person,
    permissions: session.permissions,
  };
}

export function sameInvitationAccess(
  before: Owner,
  after: UserProfile
): boolean {
  return sameMembership(before, after) && grants(before) === grants(after);
}

/** Hold actions during renewal. A changed membership or grant retires the editor. */
export class InvitationSession implements ReactiveController {
  private unsubscribe?: () => void;
  private release?: () => void;
  private revision = 0;
  private accessToken: string | null = null;
  private check?: Promise<boolean>;

  constructor(
    host: LitElement,
    private readonly owner: () => Owner | undefined,
    private readonly retire: () => void,
    private readonly onRefresh?: () => void
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    this.accessToken = localStorage.getItem('accessToken');
    this.release = currentConsoleSession()?.cache.onDispose(() => {
      ++this.revision;
      this.check = undefined;
      this.retire();
    });
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      this.accessToken = localStorage.getItem('accessToken');
      const revision = ++this.revision;
      this.check = undefined;
      if (reason !== 'refresh' || !this.accessToken) {
        this.retire();
        return;
      }
      // Suspend controls synchronously, including any in-flight write retry.
      this.onRefresh?.();
      const before = this.owner();
      // The initial profile read already rechecks the renewed identity.
      if (!before) return;
      // The API clears the profile cache after notifying subscribers.
      this.check = Promise.resolve().then(async () => {
        if (revision !== this.revision) return false;
        const profile = await getUserProfile().catch(() => null);
        if (revision !== this.revision) return false;
        this.check = undefined;
        if (profile && sameInvitationAccess(before, profile)) return true;
        this.retire();
        return false;
      });
    });
  }

  hostDisconnected(): void {
    this.unsubscribe?.();
    this.release?.();
    this.accessToken = null;
    this.check = undefined;
    ++this.revision;
  }

  /** Storage can change before the browser delivers its storage event. */
  get current(): boolean {
    return this.accessToken === localStorage.getItem('accessToken');
  }

  get checking(): boolean {
    return !!this.check;
  }

  verified = async (): Promise<boolean> => {
    while (this.check) {
      const check = this.check;
      const valid = await check;
      if (!this.check) return valid && this.current;
    }
    return this.current;
  };
}
