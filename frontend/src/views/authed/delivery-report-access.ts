import { html, nothing, type ReactiveController, type LitElement } from 'lit';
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
  type ConsoleSession,
} from '../../console-session';
import type { ConsoleReadCache } from '../../console-read-cache';
import { hasPermission, PermissionError } from '../../permissions';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from '../../utils/console-auth-identity';
import { subscribeConsolePreferences } from '../../utils/console-preferences';
import { ReportsPage } from './reports-page';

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

/** One mounted Delivery reader. Older servers have no preference scope. */
export class ReportAccess implements ReactiveController {
  private token = localStorage.getItem('accessToken');
  private readonly login = getConsoleReaderIdentity();
  private member?: string;
  private profile?: UserProfile;
  // An explicit null is the older unrestricted profile. Once we know this
  // reader uses RBAC, an absent allow-list cannot grant access.
  private knownRbac = Array.isArray(currentConsoleSession()?.permissions);
  private cache?: ConsoleReadCache;
  private stopCache?: () => void;
  private readonly detach: () => void;
  private request?: AbortController;
  private closed = false;
  private verification?: AbortController;
  private checking?: Promise<void>;
  private resume?: () => void;
  private action?: { permission: string; revoked: boolean };
  // A grant can unlock a new read, never an old response.
  private revision = 0;

  constructor(
    private readonly host: LitElement,
    private readonly withhold: () => void,
    private readonly deny: (error: PermissionError) => void,
    private readonly native?: ConsoleSession
  ) {
    const stopProfile = onUserProfileRead((profile) => this.accept(profile));
    const stopFrame = subscribeConsolePreferences((reason) => {
      if (reason === 'reset') this.expire();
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
      this.wake();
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
    if (!this.profile) return;
    const profile = currentUserProfile();
    if (!profile) void this.verify();
    else if (
      profile !== this.profile ||
      this.cache !== currentConsoleSession()?.cache
    )
      this.accept(profile);
    else if (!this.can('view_flows')) this.expire();
  }

  hostUpdated(): void {
    if (!this.native) return;
    // The shared dialog renders its submit next to Cancel. Leave Done and
    // Close available even if a renewal interrupts the review.
    this.host.renderRoot
      .querySelector('dialog.report-dialog footer button + sl-button')
      ?.toggleAttribute('disabled', !this.can('view_flows'));
  }

  disconnect(): void {
    if (this.closed) return;
    this.closed = true;
    this.host.removeController(this);
    this.request?.abort();
    this.verification?.abort();
    this.wake();
    this.checking = undefined;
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
    // Only a new permission revision in the same scope can succeed a
    // Classic cache. Native pagers always belong to their original cache.
    const before = this.cache?.scope;
    const after = next?.scope;
    if (
      before &&
      (this.native ||
        !after ||
        before.scope !== after.scope ||
        before.account !== after.account ||
        before.person !== after.person ||
        before.effectivePerson !== after.effectivePerson ||
        before.accessRevision === after.accessRevision)
    ) {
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

  private get current(): boolean {
    return (
      !this.closed &&
      !!this.token &&
      this.token === localStorage.getItem('accessToken') &&
      this.login === getConsoleReaderIdentity()
    );
  }

  /** A native page starts with the shell's verified scope. Once a renewal
   * starts it must wait for an accepted profile just like Classic. */
  can(permission: string): boolean {
    const session = currentConsoleSession();
    if (!this.current || (this.cache && this.cache !== session?.cache))
      return false;
    if (session) {
      const grants = session.permissions;
      if (grants !== null && !Array.isArray(grants)) return false;
      if (!hasPermission(grants, permission)) return false;
    }
    if (this.profile)
      return (
        matchesConsoleReader(this.profile) &&
        hasPermission(this.profile.permissions, permission)
      );
    return (
      !!this.native && !this.checking && this.native.cache === session?.cache
    );
  }

  /** Adopt the profile already used to prepare a native frame, if present. */
  useCurrentProfile(): void {
    const profile = currentUserProfile();
    if (profile) this.accept(profile);
  }

  private accept(profile: UserProfile): void {
    this.bindCache();
    if (
      !this.current ||
      !matchesMember(profile, this.token) ||
      (this.knownRbac && profile.permissions === null)
    )
      return this.expire();
    this.knownRbac ||= Array.isArray(profile.permissions);
    const identity = JSON.stringify([
      profile.id,
      profile.account_id,
      profile.person_id ?? profile.id,
    ]);
    this.member ??= identity;
    if (identity !== this.member) return this.expire();
    this.profile = profile;
    this.wake();
    if (!this.can('view_flows')) {
      this.expire();
      return;
    }
    if (this.action && !this.can(this.action.permission))
      this.action.revoked = true;
    if (!this.can('view_cost')) {
      this.revision++;
      this.withhold();
    }
    this.host.requestUpdate();
  }

  private wake = (): void => {
    if (!this.resume) return;
    this.resume();
    this.resume = undefined;
    this.host.requestUpdate();
  };

  get notice(): unknown {
    if (!this.resume) return nothing;
    return html`<p role="alert">
      Could not check report access. Changes and downloads are paused.
      <sl-button size="small" @click=${this.wake}>Retry access</sl-button>
    </p>`;
  }

  /** Keep the original operation waiting. Retry only the identity read, or
   * wake when the shell supplies its own verified answer. */
  private async checkProfile(signal: AbortSignal): Promise<void> {
    while (!signal.aborted) {
      if (!this.current) return this.expire();
      let profile: UserProfile;
      try {
        profile = await getUserProfile();
      } catch (error) {
        if (signal.aborted) return;
        if (
          !this.current ||
          !(
            error instanceof TypeError ||
            (error instanceof ApiError && error.status >= 500)
          )
        )
          return this.expire();
        this.profile = undefined;
        this.revision++;
        await new Promise<void>((resolve) => {
          this.resume = resolve;
          this.host.requestUpdate();
        });
        if (this.profile && this.profile === currentUserProfile()) return;
        continue;
      }
      if (signal.aborted) return;
      if (!profile || profile !== currentUserProfile()) return this.expire();
      if (
        profile !== this.profile ||
        this.cache !== currentConsoleSession()?.cache
      )
        this.accept(profile);
      return;
    }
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
    const read = Promise.resolve().then(() => this.checkProfile(signal));
    this.checking = Promise.race([read, changed]).finally(() => {
      if (!signal.aborted) {
        this.checking = undefined;
        this.verification = undefined;
      }
    });
    return this.checking;
  }

  /** A later grant cannot release a reply withheld by an earlier denial. */
  trackAction(permission: string): () => boolean {
    const action = { permission, revoked: false };
    this.action = action;
    return () =>
      this.action === action && !action.revoked && this.can(permission);
  }

  /** A completed write belongs to this reader, even if the token rotated.
   * Downloads still require the stricter, uninterrupted checkpoint. */
  async verified(): Promise<boolean> {
    if (this.current && (!this.native || this.profile)) await this.verify();
    while (this.checking) await this.checking;
    if (this.can('view_flows')) return true;
    this.expire();
    return false;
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
    this.request = new AbortController();
    const { signal } = this.request;
    await consoleSessionReady();
    if (signal.aborted) return;
    if (!(await this.verified()) || signal.aborted) return;
    const priced = this.can('view_cost');
    const revision = this.revision;
    try {
      const value = await fetchReport(signal);
      if (signal.aborted) return;
      if (!(await this.verified()) || signal.aborted) return;
      show(
        value,
        priced && revision === this.revision && this.can('view_cost')
      );
    } catch (error) {
      if (signal.aborted) return;
      if (!(error instanceof PermissionError) && !(await this.verified()))
        return;
      if (!signal.aborted) failed(error);
    }
  }

  /** Also pin non-report reads such as a reviewer assessment. */
  checkpoint(): () => boolean {
    const revision = this.revision;
    const request = this.request;
    const profile = this.profile;
    return () =>
      this.current &&
      profile === this.profile &&
      revision === this.revision &&
      request === this.request;
  }
}

export interface ReportPrices {
  cost_withheld?: boolean;
  cost_usd?: number | null;
}

export abstract class DeliveryPage<
  T extends ReportPrices & { id: string },
  D,
> extends ReportsPage<T, D> {
  protected readonly access: ReportAccess;
  // A stale frame can outlive a narrower profile read. Never unmask the
  // pager's old values on a grant alone. A new access scope gets a new page.
  private costRevoked = false;

  constructor(host: LitElement, session: ConsoleSession, title: string) {
    super(host, session, title);
    this.access = new ReportAccess(
      host,
      () => {
        this.costRevoked = true;
      },
      () => {
        this.disconnect();
        this.changed();
      },
      session
    );
    this.can = (key) => this.access.can(key);
    this.access.useCurrentProfile();
  }

  override disconnect(): void {
    this.access?.disconnect();
    this.shown = undefined;
    this.shownRows = undefined;
    super.disconnect();
  }

  get readable(): boolean {
    const current = currentConsoleSession();
    return (
      this.active &&
      !!current?.enabled &&
      current.cache === this.session.cache &&
      (current.permissions === null || Array.isArray(current.permissions)) &&
      hasPermission(current.permissions, 'view_flows')
    );
  }

  // Native reads can finish independently in the scoped pager. Keep the
  // mounted dialog, but don't paint new work until this reader is verified.
  private shown?: D;
  private shownRows?: T[];

  protected get holdResults(): boolean {
    const rows = this.list?.pager?.rows;
    if (!this.can('view_flows'))
      return this.shown !== this.data || this.shownRows !== rows;
    this.shown = this.data;
    this.shownRows = rows;
    return false;
  }

  protected override open(
    dialog: Parameters<ReportsPage<T, D>['open']>[0]
  ): void {
    super.open({
      ...dialog,
      body: () => html`${this.access.notice}${dialog.body()}`,
      submit: () => {
        if (!this.can('view_flows')) return;
        return dialog.submit();
      },
    });
  }

  protected get pageConfirmed(): boolean {
    const pager = this.list?.pager;
    return (
      this.filterTimer === undefined &&
      !!pager?.ready &&
      !pager.loading &&
      !pager.pageFailed
    );
  }

  protected get pageWithheld(): boolean {
    return !!this.list?.pager?.pages.some(
      (page) => 'cost_withheld' in page && page.cost_withheld === true
    );
  }

  protected get pageGranted(): boolean {
    return !!this.list?.pager?.pages.every(
      (page) => 'cost_withheld' in page && page.cost_withheld === false
    );
  }

  protected get mayReadCost(): boolean {
    return (
      this.readable &&
      !this.costRevoked &&
      this.can('view_cost') &&
      !this.pageWithheld
    );
  }
}
