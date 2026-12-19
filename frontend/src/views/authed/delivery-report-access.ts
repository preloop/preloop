import type { ReactiveController, ReactiveControllerHost } from 'lit';
import {
  ApiError,
  currentUserProfile,
  getUserProfile,
  onApiCachesInvalidated,
  onUserProfileRead,
  sameTokenMembership,
  tokenSubject,
  type UserProfile,
} from '../../api';
import {
  consoleSessionReady,
  currentConsoleSession,
  matchesConsoleReader,
} from '../../console-session';
import type { ConsoleReadCache } from '../../console-read-cache';
import type { DeliveryReportRow } from '../../delivery-reports-api';
import { hasPermission, PermissionError } from '../../permissions';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from '../../utils/console-auth-identity';
import { subscribeConsolePreferences } from '../../utils/console-preferences';
import { visibleDeliveryReport } from './execution-cost';

function matchesMember(profile: UserProfile, token: string | null): boolean {
  const valid = (value: string): boolean =>
    typeof value === 'string' && !!value.trim();
  if (
    !matchesConsoleReader(profile) ||
    !valid(profile.id) ||
    !valid(profile.account_id) ||
    (profile.person_id != null && !valid(profile.person_id)) ||
    !(profile.permissions === null || profile.permissions?.every(valid))
  )
    return false;
  // Older logins may be opaque or identify only the subject. Always pin
  // the account and person returned by the authenticated profile as well.
  const identity = getConsoleAuthIdentity(token);
  return (
    !tokenSubject(token) ||
    identity === JSON.stringify([profile.id, profile.account_id]) ||
    identity === JSON.stringify([profile.id, null])
  );
}

/** One mounted Classic reader. Older servers have no preference scope. */
export class ClassicReportAccess implements ReactiveController {
  private token = localStorage.getItem('accessToken');
  private readonly login = getConsoleReaderIdentity();
  private member?: string;
  private profile?: UserProfile;
  private cache?: ConsoleReadCache;
  private stopCache?: () => void;
  private readonly detach: () => void;
  private request?: AbortController;
  private closed = false;
  private verification?: AbortController;
  private checking?: Promise<void>;
  private unavailable = false;
  private resumeRead?: () => void;
  // A grant can unlock a new read, never an old response.
  private revision = 0;

  constructor(
    private readonly host: ReactiveControllerHost,
    private readonly withhold: () => void,
    private readonly deny: (error: PermissionError) => void,
    private readonly verified?: () => void
  ) {
    const stopProfile = onUserProfileRead((profile) => this.accept(profile));
    const stopFrame = subscribeConsolePreferences((reason) => {
      if (reason === 'revoked') this.expire();
      else this.reconcile();
    });
    const stopAuth = onApiCachesInvalidated((reason) => {
      const next = localStorage.getItem('accessToken');
      if (
        reason !== 'refresh' ||
        !sameTokenMembership(this.token, next) ||
        this.login !== getConsoleReaderIdentity()
      ) {
        this.expire();
        return;
      }
      this.token = next;
      this.profile = undefined;
      this.revision++;
      this.host.requestUpdate();
      this.verification?.abort();
      // The API clears the previous profile after notifying subscribers.
      this.checking = undefined;
      void this.verify();
    });
    this.detach = () => {
      stopProfile();
      stopFrame();
      stopAuth();
    };
    this.bindCache();
    host.addController(this);
  }

  /** Recheck a stale profile on activity, without a timer or report replay. */
  hostUpdate(): void {
    if (!this.current) return this.expire();
    if (this.profile && !currentUserProfile()) void this.verify();
  }

  disconnect(): void {
    if (this.closed) return;
    this.closed = true;
    this.host.removeController(this);
    this.request?.abort();
    this.verification?.abort();
    this.checking = undefined;
    this.resumeRead = undefined;
    this.stopCache?.();
    this.detach();
  }

  private expire(): void {
    if (this.closed) return;
    this.disconnect();
    this.deny(new PermissionError('Report access changed.', 'view_flows'));
  }

  private bindCache(): void {
    const next = currentConsoleSession()?.cache;
    if (this.closed || this.cache === next) return;
    if (this.cache && this.cache.scope.scope !== next?.scope.scope) {
      this.expire();
      return;
    }
    this.stopCache?.();
    this.cache = next;
    // The shell disposes the previous cache just before publishing its
    // successor. A new permission revision can still be the same reader.
    this.stopCache = next?.onDispose(() =>
      queueMicrotask(() => this.reconcile())
    );
  }

  private reconcile(): void {
    this.bindCache();
    if (this.closed) return;
    const profile = currentUserProfile();
    if (profile) this.accept(profile);
    else if (!this.checking) void this.verify();
  }

  get active(): boolean {
    return !this.closed;
  }

  get needsRetry(): boolean {
    return this.active && this.unavailable;
  }

  private get current(): boolean {
    return (
      !this.closed &&
      !!this.token &&
      this.token === localStorage.getItem('accessToken') &&
      this.login === getConsoleReaderIdentity()
    );
  }

  can(permission: string): boolean {
    const session = currentConsoleSession();
    return (
      this.current &&
      !!this.profile &&
      (!this.cache || this.cache === session?.cache) &&
      matchesConsoleReader(this.profile) &&
      hasPermission(this.profile.permissions, permission) &&
      hasPermission(session?.permissions, permission)
    );
  }

  private accept(profile: UserProfile): void {
    this.bindCache();
    if (!this.current || !matchesMember(profile, this.token))
      return this.expire();
    const identity = JSON.stringify([
      profile.id,
      profile.account_id,
      profile.person_id ?? profile.id,
    ]);
    this.member ??= identity;
    if (identity !== this.member) return this.expire();
    this.profile = profile;
    if (!this.can('view_flows')) {
      this.expire();
      return;
    }
    if (!this.can('view_cost')) {
      this.revision++;
      this.withhold();
    }
    this.unavailable = false;
    this.verified?.();
    this.host.requestUpdate();
    this.resumeRead?.();
  }

  /** Share the shell's profile read. An older unresolved check must not
   * block the next renewal or authorize a later report. */
  private verify(): Promise<void> {
    if (this.checking) return this.checking;
    this.verification = new AbortController();
    const { signal } = this.verification;
    const changed = new Promise<void>((resolve) =>
      signal.addEventListener('abort', () => resolve(), { once: true })
    );
    const read = Promise.resolve().then(async () => {
      if (signal.aborted) return;
      if (!this.current) return this.expire();
      try {
        await getUserProfile();
      } catch (error) {
        if (signal.aborted) return;
        if (!this.current) return this.expire();
        if (!currentUserProfile()) {
          const transient =
            error instanceof TypeError ||
            (error instanceof ApiError && error.status >= 500);
          if (!transient) return this.expire();
          // Keep the pinned reader and any mounted draft, never the grants.
          this.profile = undefined;
          this.unavailable = true;
          this.revision++;
          this.host.requestUpdate();
          return;
        }
      }
      if (signal.aborted) return;
      const profile = currentUserProfile();
      if (!profile) this.expire();
      else if (
        profile !== this.profile ||
        this.cache !== currentConsoleSession()?.cache
      )
        this.accept(profile);
    });
    this.checking = Promise.race([read, changed]).finally(() => {
      if (!signal.aborted) {
        this.checking = undefined;
        this.verification = undefined;
      }
    });
    return this.checking;
  }

  /** A superseded response cannot replace a newer report. A read spanning
   * a renewal can supply work, but never restore old prices on a later grant. */
  async read<T>(
    fetchReport: (signal: AbortSignal) => Promise<T>,
    show: (value: T, priced: boolean) => void,
    failed: (error: unknown) => void
  ): Promise<void> {
    if (!this.current) return this.expire();
    this.request?.abort();
    this.resumeRead = undefined;
    this.request = new AbortController();
    const { signal } = this.request;
    const ready = (): boolean => {
      if (signal.aborted) return false;
      if (this.current && this.unavailable) {
        // A fresh profile (including the shell's retry) can resume only
        // the latest GET. Never retain a reply or resubmit a write.
        this.resumeRead = () => void this.read(fetchReport, show, failed);
        return false;
      }
      if (this.can('view_flows')) return true;
      this.expire();
      return false;
    };
    await consoleSessionReady();
    if (signal.aborted) return;
    await this.verify();
    while (this.checking) await this.checking;
    if (!ready()) return;
    const priced = this.can('view_cost');
    const revision = this.revision;
    try {
      const value = await fetchReport(signal);
      if (signal.aborted) return;
      if (!currentUserProfile() && !this.unavailable) await this.verify();
      while (this.checking) await this.checking;
      if (!ready()) return;
      show(
        value,
        priced && revision === this.revision && this.can('view_cost')
      );
    } catch (error) {
      if (signal.aborted) return;
      if (!this.current) return this.expire();
      failed(error);
    }
  }

  /** Also pin non-report reads such as a reviewer assessment. */
  checkpoint(): () => boolean {
    const revision = this.revision;
    const request = this.request;
    return () =>
      this.current && revision === this.revision && request === this.request;
  }
}

/** Project before storing the response, including legacy unmarked reports. */
export function projectReport<T extends DeliveryReportRow>(
  row: T,
  priced: boolean
): T {
  return visibleDeliveryReport(priced ? row : { ...row, cost_withheld: true });
}
