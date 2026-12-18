import {
  html,
  type ReactiveController,
  type ReactiveControllerHost,
  type TemplateResult,
} from 'lit';
import {
  currentUserProfile,
  getUserProfile,
  onApiCachesInvalidated,
  onUserProfileRead,
  type UserProfile,
} from '../api';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../console-session';
import { hasPermission } from '../permissions';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { formatUsd, formatUsdExact } from '../utils/money';
import { sessionCost, sessionCostWithheld } from '../utils/session-observer';

/** Classic also runs on servers with no console preferences endpoint. */
export class SessionCostAccess implements ReactiveController {
  private unsubscribe?: () => void;
  private stopFrame?: () => void;
  private generation = 0;
  private readonly login = getConsoleReaderIdentity();
  private identity?: string;
  private scope?: string;
  private profile?: UserProfile;
  private recheckAfter = 0;

  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }

  get allowed(): boolean {
    return (
      !!this.profile &&
      (!this.scope ||
        this.scope === currentConsoleSession()?.cache.scope.scope) &&
      this.login === getConsoleReaderIdentity() &&
      matchesConsoleReader(this.profile) &&
      hasPermission(this.profile.permissions, 'view_cost') &&
      hasPermission(currentConsoleSession()?.permissions, 'view_cost')
    );
  }

  hostConnected(): void {
    const stopProfile = onUserProfileRead((profile) => {
      if (this.identity) this.apply(profile);
    });
    const stopReset = onApiCachesInvalidated((reason) => {
      this.profile = undefined;
      this.host.requestUpdate();
      // The API drops its old profile and in-flight reads after notifying us.
      const generation = ++this.generation;
      if (reason === 'refresh' || this.identity)
        queueMicrotask(() => void this.verify(generation));
    });
    this.unsubscribe = () => {
      stopProfile();
      stopReset();
    };
    void this.verify(++this.generation);
  }

  hostDisconnected(): void {
    ++this.generation;
    this.unsubscribe?.();
    this.stopFrame?.();
    this.profile = undefined;
  }

  /** Revalidate a mounted reader on its next update, never on a timer.
   * Hosts share the API request. A failed read waits for later activity. */
  hostUpdate(): void {
    if (
      !this.profile ||
      Date.now() < this.recheckAfter ||
      currentUserProfile() ||
      this.login !== getConsoleReaderIdentity() ||
      (this.scope && this.scope !== currentConsoleSession()?.cache.scope.scope)
    )
      return;
    this.recheckAfter = Infinity;
    void this.verify(++this.generation);
  }

  private async verify(generation: number): Promise<void> {
    if (
      generation !== this.generation ||
      !this.login ||
      this.login !== getConsoleReaderIdentity()
    )
      return;
    const profile = await getUserProfile().catch(() => null);
    if (generation !== this.generation) return;
    if (!profile) {
      this.recheckAfter = Date.now() + 1000;
      return;
    }
    if (profile !== this.profile) this.apply(profile);
  }

  private apply(profile: UserProfile): void {
    this.recheckAfter = 0;
    this.stopFrame?.();
    if (
      !matchesConsoleReader(profile) ||
      this.login !== getConsoleReaderIdentity()
    ) {
      this.profile = undefined;
      this.host.requestUpdate();
      return;
    }
    const identity = JSON.stringify([
      profile.id,
      profile.account_id,
      profile.person_id,
    ]);
    // Never redisplay the previous member's rows under a new profile.
    this.identity ??= identity;
    const cache = currentConsoleSession()?.cache;
    this.scope ??= cache?.scope.scope;
    this.stopFrame = cache?.onDispose(() => this.host.requestUpdate());
    this.profile = identity === this.identity ? profile : undefined;
    this.host.requestUpdate();
  }

  /** Exact tooltip and rounded amount must follow the same decision. */
  figure(row: unknown, parent?: unknown): TemplateResult {
    if (
      !this.allowed ||
      sessionCostWithheld(parent) ||
      sessionCostWithheld(row)
    ) {
      return html`<span title="Spend is restricted">Withheld</span>`;
    }
    const amount = sessionCost(row);
    return amount === null
      ? html`Unknown`
      : html`<span title=${formatUsdExact(amount)}>${formatUsd(amount)}</span>`;
  }
}
