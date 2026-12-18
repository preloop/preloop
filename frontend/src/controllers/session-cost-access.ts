import {
  html,
  type ReactiveController,
  type ReactiveControllerHost,
  type TemplateResult,
} from 'lit';
import { getUserProfile, onApiCachesInvalidated } from '../api';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import { formatUsd, formatUsdExact } from '../utils/money';
import { sessionCost, sessionCostWithheld } from '../utils/session-observer';

/** Classic also runs on servers with no console preferences endpoint. */
export class SessionCostAccess implements ReactiveController {
  private unsubscribe?: () => void;
  private generation = 0;
  private readonly login = getConsoleAuthIdentity();
  private identity?: string;
  private permitted = false;

  constructor(private readonly host: ReactiveControllerHost) {
    host.addController(this);
  }

  get allowed(): boolean {
    return (
      this.permitted &&
      this.login === getConsoleAuthIdentity() &&
      hasPermission(currentConsoleSession()?.permissions, 'view_cost')
    );
  }

  hostConnected(): void {
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      this.permitted = false;
      this.host.requestUpdate();
      // The API drops its old profile and in-flight reads after notifying us.
      const generation = ++this.generation;
      if (reason === 'refresh' || this.identity)
        queueMicrotask(() => void this.verify(generation));
    });
    void this.verify(++this.generation);
  }

  hostDisconnected(): void {
    ++this.generation;
    this.unsubscribe?.();
    this.permitted = false;
  }

  private async verify(generation: number): Promise<void> {
    if (
      generation !== this.generation ||
      !this.login ||
      this.login !== getConsoleAuthIdentity()
    )
      return;
    const profile = await getUserProfile().catch(() => null);
    if (generation !== this.generation || !profile?.id) return;
    const identity = JSON.stringify([
      profile.id,
      profile.account_id,
      profile.person_id,
    ]);
    // Never redisplay the previous member's rows under a new profile.
    this.identity ??= identity;
    this.permitted =
      identity === this.identity &&
      (profile.permissions == null || Array.isArray(profile.permissions)) &&
      hasPermission(profile.permissions, 'view_cost');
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
