import {
  css,
  html,
  LitElement,
  nothing,
  type PropertyValues,
  unsafeCSS,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  fetchWithAuth,
  listRunnerFlowGrants,
  revokeRunnerFlowGrant,
  type RunnerFlowGrant,
} from '../api';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { REST_API_PREFIX } from '../api-path';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { deliveryFailureText } from '../services/chat-api';
import { formatCount, formatCountExact } from '../utils/count-format';
import { parseUTCDate } from '../utils/date';

/** `GET /approval-requests/stats`: account-wide decision counts. */
export interface InboxStats {
  total: number;
  pending: number;
  approved: number;
  declined: number;
  expired: number;
  human_approved: number;
  human_declined: number;
  auto_approved_by_bypass: number;
  avg_response_minutes: number | null;
  has_native_delivery_warning?: boolean;
  chat_delivery_failures?: Array<{
    provider: string;
    count: number;
    since: string;
    reason: string;
  }>;
}

function isStats(value: unknown): value is InboxStats {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as InboxStats).total === 'number'
  );
}

/** One account read shared by both tabs while the page is open. */
let statsScope: ConsoleReadCache | undefined;
let statsRequest: Promise<InboxStats | null> | null = null;

/** Read the decision counts; `null` without approval access or on error. */
export function readInboxStats(fresh = false): Promise<InboxStats | null> {
  const cache = currentConsoleSession()?.cache;
  if (!statsRequest || fresh || cache !== statsScope) {
    statsScope = cache;
    statsRequest = fetchWithAuth(REST_API_PREFIX + '/approval-requests/stats')
      .then(async (response) => {
        const data = response.ok ? await response.json() : null;
        return isStats(data) ? data : null;
      })
      .catch(() => null);
  }
  return statsRequest;
}

/** Forget the shared read, for tests and after a decision. */
export function resetInboxStats(): void {
  statsScope = undefined;
  statsRequest = null;
}

/** "avg response 4m" or "2h"; null before any decision. */
export function averageResponse(minutes: number | null): string | null {
  if (!minutes || minutes <= 0) return null;
  return minutes < 60
    ? `${Math.round(minutes)}m`
    : `${Math.round(minutes / 60)}h`;
}

/**
 * What the Inbox says about itself beside the queue.
 *
 * On Waiting: whether notices reach people (chat delivery failures and
 * native approvals with nowhere to go), since a request nobody hears about
 * waits until it expires. On Decided: the account's decision counts and the
 * standing "always allow on my runner" grants, which are decisions too and
 * are revoked here.
 */
@customElement('inbox-summary')
export class InboxSummary extends LitElement {
  @property() mode: 'waiting' | 'decided' = 'waiting';
  /** A waiting row carries the native delivery warning in its arguments. */
  @property({ type: Boolean, attribute: 'native-warning' })
  nativeWarning = false;

  @state() private stats: InboxStats | null = null;
  @state() private grants: RunnerFlowGrant[] = [];
  @state() private grantError = '';
  @state() private revoking = '';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .banner {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: flex-start;
        margin: var(--sl-spacing-small) 0;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-large);
        font-size: var(--console-text-body);
        background: var(--console-surface);
        border-left: 3px solid var(--sl-color-warning-600);
      }
      .banner.danger {
        border-left-color: var(--sl-color-danger-600);
      }
      .banner p {
        margin: 0;
      }
      .banner p + p {
        margin-top: 4px;
      }
      .strip {
        display: flex;
        flex-wrap: wrap;
        gap: 2px var(--sl-spacing-x-small);
        margin: var(--sl-spacing-small) 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .strip strong {
        color: var(--sl-color-neutral-900);
        font-weight: 600;
      }
      details {
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      summary {
        cursor: pointer;
      }
      ul {
        margin: var(--sl-spacing-x-small) 0 0;
        padding: 0;
        list-style: none;
      }
      li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      a {
        color: var(--console-link-color);
      }
      code {
        font-family: var(--sl-font-mono);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px), (pointer: coarse) {
        summary,
        li sl-button {
          min-height: 44px;
          display: flex;
          align-items: center;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    const cache = currentConsoleSession()?.cache;
    this.release = cache?.onDispose(() => {
      this.stats = null;
      this.grants = [];
      this.grantError = '';
      if (statsScope === cache) resetInboxStats();
    });
    void readInboxStats().then((stats) => {
      if (this.isConnected && !cache?.disposed) this.stats = stats;
    });
    if (this.hasUpdated && this.mode === 'decided') void this.loadGrants();
  }

  protected updated(changed: PropertyValues<this>): void {
    if (changed.has('mode') && this.mode === 'decided') void this.loadGrants();
  }

  private release?: () => void;

  disconnectedCallback(): void {
    this.release?.();
    super.disconnectedCallback();
  }

  private async loadGrants(): Promise<void> {
    const session = currentConsoleSession();
    const cache = session?.cache;
    // Reading them needs this permission. Asking without it only records a
    // refusal against the person.
    if (!hasPermission(session?.permissions, 'execute_flows')) return;
    try {
      const grants = await listRunnerFlowGrants();
      if (this.isConnected && !cache?.disposed)
        this.grants = Array.isArray(grants) ? grants : [];
    } catch {
      // Grants are a runner owner's; anyone else simply has none to list.
      this.grants = [];
    }
  }

  private async revoke(grant: RunnerFlowGrant): Promise<void> {
    if (this.revoking) return;
    this.revoking = grant.id;
    this.grantError = '';
    try {
      await revokeRunnerFlowGrant(grant.id);
      this.grants = this.grants.filter((row) => row.id !== grant.id);
    } catch (error) {
      this.grantError =
        error instanceof Error ? error.message : 'Could not revoke the grant.';
    } finally {
      this.revoking = '';
    }
  }

  private renderBanners(): unknown {
    const failures = this.stats?.chat_delivery_failures ?? [];
    const native =
      this.nativeWarning || this.stats?.has_native_delivery_warning;
    return html`${
      failures.length
        ? html`<div class="banner danger" role="alert" data-chat-delivery>
            <div>
              ${failures.map(
                ({ provider, count, since, reason }) =>
                  html`<p>
                    <strong
                      >${count} ${count === 1 ? 'approval' : 'approvals'} could
                      not be delivered to
                      ${provider.charAt(0).toUpperCase() + provider.slice(1)}
                      since ${parseUTCDate(since).toLocaleString()}.</strong
                    >
                    ${deliveryFailureText(reason)}
                  </p>`
              )}
              <p>
                They are waiting here.
                <a href=${consoleHref('/console/settings/chat')}
                  >Review chat connections</a
                >
              </p>
            </div>
          </div>`
        : nothing
    }
    ${
      native
        ? html`<div class="banner" role="status" data-native-delivery>
            <p>
              A native tool approval had no mobile or chat destination. Email
              alone may leave an agent waiting. Decide it here, set up
              <a
                href=${consoleHref('/console/settings/notification-preferences')}
                >notifications</a
              >, or run <code>preloop agents pause</code> on the agent's machine
              to turn off the local gate for now.
            </p>
          </div>`
        : nothing
    }`;
  }

  private renderStrip(): unknown {
    const stats = this.stats;
    if (!stats || stats.total === 0) return nothing;
    const count = (value: number) =>
      html`<strong title=${formatCountExact(value)}
        >${formatCount(value)}</strong
      >`;
    const facts: unknown[] = [
      html`${count(stats.total)} requests across the account`,
      html`${count(Math.max(0, stats.approved - (stats.auto_approved_by_bypass || 0)))}
      approved`,
      html`${count(stats.declined)} denied`,
      html`${count(stats.expired)} not answered`,
    ];
    if (stats.auto_approved_by_bypass > 0)
      facts.push(
        html`<span
          title="Allowed by a bypass or an auto-approve rule without waiting for anyone"
          >${count(stats.auto_approved_by_bypass)} auto-approved</span
        >`
      );
    const decided = stats.human_approved + stats.human_declined;
    if (decided > 0)
      facts.push(
        html`<span
          title="Share of the requests a person decided that were approved. Timeouts and auto-approvals are not decisions."
          >${count(stats.human_approved)} of ${count(decided)} decided by a
          person approved</span
        >`
      );
    const avg = averageResponse(stats.avg_response_minutes);
    if (avg) facts.push(html`avg response <strong>${avg}</strong>`);
    return html`<div class="strip" data-stat-strip aria-label="Decision counts">
      ${facts.map(
        (fact, index) =>
          html`${index ? html`<span aria-hidden="true">·</span>` : nothing}<span
              >${fact}</span
            >`
      )}
    </div>`;
  }

  private renderGrants(): unknown {
    if (!this.grants.length) return nothing;
    return html`<details data-flow-grants>
      <summary>Always allowed on your runners (${this.grants.length})</summary>
      <ul>
        ${this.grants.map(
          (grant) =>
            html`<li>
              <span
                >${grant.flow_name || 'A flow'} on
                ${grant.runner_name || 'a runner'}</span
              >
              <sl-button
                size="small"
                variant="text"
                ?loading=${this.revoking === grant.id}
                aria-label=${`Revoke ${grant.flow_name || 'flow'} on ${grant.runner_name || 'runner'}`}
                @click=${() => this.revoke(grant)}
                >Revoke</sl-button
              >
            </li>`
        )}
      </ul>
      ${
        this.grantError
          ? html`<p role="alert">${this.grantError}</p>`
          : html`<p>Revoking makes later runs of the flow ask again.</p>`
      }
    </details>`;
  }

  render(): unknown {
    return this.mode === 'decided'
      ? html`${this.renderStrip()} ${this.renderGrants()}`
      : this.renderBanners();
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-summary': InboxSummary;
  }
}
