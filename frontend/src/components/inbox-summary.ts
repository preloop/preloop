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
import type { InboxCounts } from '../console-inbox-item';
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
  const session = currentConsoleSession();
  // Without approval access the answer is known: nothing to count.
  if (session?.enabled && !hasPermission(session.permissions, 'view_approvals'))
    return Promise.resolve(null);
  const cache = session?.cache;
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
 * waits until it expires. On Decided: how the listed decisions ended and the
 * standing "always allow on my runner" grants, which are decisions too and
 * are revoked here.
 */
@customElement('inbox-summary')
export class InboxSummary extends LitElement {
  @property() mode: 'waiting' | 'decided' = 'waiting';
  /** The counts of the list beside it, so every total shares one scope. */
  @property({ attribute: false }) counts?: InboxCounts;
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
        margin: var(--sl-spacing-small) 0;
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
      // Only people who decide can be reached, so only they can set it up.
      hasPermission(currentConsoleSession()?.permissions, 'decide_approvals') &&
      (this.nativeWarning || this.stats?.has_native_delivery_warning);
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

  /** How the listed decisions ended: the same rows, range and filters. */
  private renderStrip(): unknown {
    const ends = this.counts?.outcomes;
    if (!ends || !this.counts?.decided) return nothing;
    const { approved = 0, declined = 0, expired = 0, cancelled = 0 } = ends;
    const { pending = 0, did_not_run = 0, by_person = 0, auto = 0 } = ends;
    const { worker_answers: answers = 0 } = ends;
    const count = (value: number) =>
      html`<strong title=${formatCountExact(value)}
        >${formatCount(value)}</strong
      >`;
    const other =
      this.counts.decided -
      (approved + declined + expired + cancelled + pending + answers);
    const facts = (
      [
        [approved, 'approved'],
        [declined, 'denied'],
        [expired, 'not answered'],
        [cancelled, 'dismissed or cancelled'],
        [pending, 'waiting on others'],
        [answers, answers === 1 ? 'worker answer' : 'worker answers'],
        [other, 'access and extension decisions'],
      ] as const
    )
      .filter(([value]) => value > 0)
      .map(([value, word]) => html`${count(value)} ${word}`);
    // A part of the numbers before it, so it says which.
    if (did_not_run)
      facts.push(html`${count(did_not_run)} of the approved did not run`);
    if (auto)
      facts.push(
        html`<span title="Approved at the deadline, by a bypass or by a setting"
          >${count(auto)} approved without a person</span
        >`
      );
    if (by_person) facts.push(html`${count(by_person)} decided by a person`);
    const avg = averageResponse(ends.avg_response_minutes ?? null);
    if (avg) facts.push(html`answered in <strong>${avg}</strong> on average`);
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
