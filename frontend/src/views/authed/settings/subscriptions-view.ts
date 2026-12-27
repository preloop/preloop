import { repeat } from 'lit/directives/repeat.js';
import '../../../components/codex-sign-in';
import {
  SOURCE_LABELS,
  needsSignIn,
  subscriptionMoney,
  subscriptionState,
  windowTone,
} from '../../../components/subscription-card';
export { windowTone };
import '../../../components/subscription-edit-dialog';
import { disclose } from '../../../console-motion';
import { pinControl } from '../../../components/pin-view';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import { refreshInboxCount } from '../../../console-inbox-item';
import { settingsPager, settingsRows } from './settings-list';
import type { ConsolePager } from '../../../console-paging';

import { settingsBadge, settingsStyles } from './settings-sections';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isNewConsole } from '../../../utils/console-preferences';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  getSubscriptions,
  getUserProfile,
  hasPermission,
  mergeSubscriptionLogins,
  type SubscriptionMergePlan,
  type SubscriptionEditor,
  type SubscriptionOverview,
  type ProviderSubscription,
  type ProviderSubscriptionSeat,
  type SubscriptionListResponse,
  type SubscriptionProviderNote,
  type SubscriptionQuotaWindow,
  type SubscriptionRow,
} from '../../../api';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../../../styles/console-styles.css?inline';
import '../../../components/view-header.ts';
import {
  formatAbsoluteTime,
  formatFutureRelativeTime,
  formatRelativeTime,
} from '../../../utils/date';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';

interface SeatRow {
  id: string;
  seat: ProviderSubscriptionSeat;
  group: Omit<ProviderSubscription, 'seats'>;
  logins: SubscriptionRow[];
}

/**
 * Settings > Subscriptions: every subscription login the account holds
 * (Claude Code, ChatGPT/Codex) and how much of each usage window it has
 * spent, as the provider last reported it on a gateway response.
 *
 * Its own page rather than a Cost card: quota is a current state of a
 * credential, not a figure over the Cost page's time range.
 */
@customElement('subscriptions-view')
export class SubscriptionsView extends LitElement {
  @state() private data: SubscriptionListResponse | null = null;
  @state() private error: string | null = null;
  @state() private loading = true;

  @state() private canMerge = false;
  @state() private canSignIn = false;
  @state() private mergeSeat: string | null = null;
  @state() private preview: SubscriptionMergePlan | null = null;
  @state() private applying = false;
  @state() private mergeError = '';

  static styles = [
    settingsStyles,
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      .summary-line {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
        font-size: var(--console-text-body, 14px);
        margin: 16px 0;
      }
      .missing {
        color: var(--sl-color-warning-700);
      }
      .switch {
        border: none;
        background: none;
        color: var(--console-link-color, var(--sl-color-primary-700));
        font: inherit;
        cursor: pointer;
      }
      details.provider-notes {
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        padding: 16px 0;
        font-size: var(--console-text-body, 14px);
      }
      .provider-notes summary {
        cursor: pointer;
        font-weight: 600;
      }
      .table-card::part(body) {
        overflow-x: auto;
      }
      @media (max-width: 760px) {
        .styled-table,
        .styled-table tbody,
        .styled-table tr,
        .styled-table td,
        .styled-table th.group-heading {
          display: block;
          width: auto;
          min-width: 0;
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .styled-table thead {
          position: absolute;
          clip-path: inset(50%);
          width: 1px;
          overflow: hidden;
        }
        .styled-table td[data-label]::before {
          content: attr(data-label);
          display: block;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .styled-table .windows {
          min-width: 0;
        }
      }
      .windows {
        display: grid;
        gap: var(--sl-spacing-x-small);
        min-width: 240px;
      }
      .window-line {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-meta, 13px);
      }
      .window-label {
        font-weight: 600;
      }
      .meter {
        height: 6px;
        border-radius: 3px;
        background: var(--console-hairline, var(--sl-color-neutral-200));
        overflow: hidden;
      }
      .meter > span {
        display: block;
        height: 100%;
        background: var(--sl-color-neutral-600);
      }
      .meter.warning > span {
        background: var(--sl-color-warning-600);
      }
      .meter.danger > span {
        background: var(--sl-color-danger-600);
      }
      .muted {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }
      .stack {
        display: grid;
        gap: 2px;
      }
      td {
        vertical-align: top;
      }
      .group-heading {
        text-align: left;
        background: var(--sl-color-neutral-50);
        border-block-start: 1px solid var(--console-hairline);
      }
      .group-heading .muted {
        margin-inline-start: var(--sl-spacing-small);
        font-weight: normal;
      }
      td.owner {
        min-width: 120px;
      }
      .provider-notes {
        margin-top: var(--sl-spacing-large);
      }
      .provider-notes dt {
        font-weight: 600;
        margin-top: var(--sl-spacing-small);
      }
      .provider-notes dd {
        margin: 2px 0 0;
      }
    `,
  ];

  private pager?: ConsolePager<SeatRow>;
  private providers?: SubscriptionProviderNote[];
  private generation = 0;
  private release?: () => void;
  @state() private search = '';
  private searchTimer?: number;

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('signed-in', this.signedIn);
    void this.load();
    const generation = this.generation;
    void getUserProfile()
      .then((profile) => {
        if (this.generation !== generation) return;
        this.canManage = hasPermission(profile.permissions, 'manage_budgets');
        this.canSignIn = hasPermission(profile.permissions, 'edit_ai_models');
        this.canMerge =
          hasPermission(profile.permissions, 'manage_agents') &&
          hasPermission(profile.permissions, 'manage_budgets');
      })
      .catch(() => {
        if (this.generation === generation) this.canMerge = false;
      });
  }

  private clear = (): void => {
    window.clearTimeout(this.searchTimer);
    this.generation++;
    this.release?.();
    this.pager?.disconnect();
    this.pager = undefined;
    this.providers = undefined;
    this.overview = undefined;
    this.vacant = [];
    this.editor = undefined;
    this.canManage = false;
    this.opened = this.search = this.mergeError = '';
    this.canMerge = this.canSignIn = this.applying = false;
    this.mergeSeat = this.preview = this.data = null;
    this.error = 'Unavailable in this scope.';
  };

  disconnectedCallback(): void {
    this.removeEventListener('signed-in', this.signedIn);
    this.clear();
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    window.clearTimeout(this.searchTimer);
    const generation = this.generation;
    const session = await consoleSessionReady();
    if (!this.isConnected || generation !== this.generation) return;
    if (isNewConsole() && !session?.enabled) return;
    this.loading = true;
    if (session?.enabled) {
      this.release?.();
      this.error = null;
      this.release = session.cache.onDispose(this.clear);
      this.pager?.disconnect();
      this.pager = settingsPager<SeatRow, SubscriptionListResponse>(
        session.cache,
        {
          resource: 'seats',
          path: '/account/subscriptions/seats',
          countPath: '/account/subscriptions/seats/count',
          filters: {
            q: this.search.trim(),
            ...(this.search.trim() && this.overview
              ? { include_overview: 'false' }
              : {}),
          },
          changed: () => this.requestUpdate(),
          missing: this.clear,
          project: (data) => {
            this.providers = data.providers;
            if (data.overview) {
              this.overview = data.overview;
              this.vacant =
                data.provider_subscriptions?.filter((g) => !g.seats.length) ??
                [];
            }
            const logins = new Map(
              data.subscriptions.map((item) => [item.id, item])
            );
            return (data.provider_subscriptions ?? []).flatMap(
              ({ seats, ...group }) =>
                seats.map((seat) => ({
                  id: seat.id.replace(/^claude-org-device:/, ''),
                  group,
                  seat,
                  logins: seat.login_ids.flatMap((id) => logins.get(id) ?? []),
                }))
            );
          },
        }
      );
      await this.pager.refresh();
      return;
    }
    try {
      const data = await getSubscriptions();
      if (generation !== this.generation) return;
      this.data = data;
      this.error = null;
    } catch (error) {
      if (generation !== this.generation) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to load subscriptions';
    } finally {
      this.loading = false;
    }
  }

  /** The one step that restores a Codex login, where this person may do it. */
  private renderSignIn(row: SubscriptionRow) {
    return this.canSignIn && row.sign_in
      ? html`<codex-sign-in login-id=${row.id}></codex-sign-in>`
      : nothing;
  }

  private signedIn = async (): Promise<void> => {
    currentConsoleSession()?.cache.invalidate('seats', 'seats.count');
    await this.load();
    void refreshInboxCount();
  };

  private async previewMerge(seatId: string): Promise<void> {
    const generation = this.generation;
    this.mergeSeat = seatId;
    this.preview = null;
    this.mergeError = '';
    try {
      const plan = await mergeSubscriptionLogins(seatId);
      if (generation === this.generation && this.mergeSeat === seatId)
        this.preview = plan;
    } catch (error) {
      if (generation === this.generation && this.mergeSeat === seatId)
        this.mergeError =
          error instanceof Error
            ? error.message
            : 'Could not preview the merge.';
    }
  }

  private async applyMerge(): Promise<void> {
    if (!this.preview || !this.mergeSeat || this.applying) return;
    const generation = this.generation;
    this.applying = true;
    try {
      await mergeSubscriptionLogins(this.mergeSeat, this.preview);
      if (generation !== this.generation) return;
      this.mergeSeat = null;
      currentConsoleSession()?.cache.invalidate('seats', 'seats.count');
      await this.load();
    } catch (error) {
      if (generation !== this.generation) return;
      this.preview = null;
      this.mergeError =
        error instanceof Error
          ? error.message
          : 'The merge could not be completed.';
    } finally {
      if (generation === this.generation) this.applying = false;
    }
  }

  private renderMergeDialog() {
    if (!this.mergeSeat) return nothing;
    return html`<sl-dialog
      open
      label="Merge subscription logins"
      @sl-request-close=${(event: Event) => {
        if (this.applying) event.preventDefault();
        else this.mergeSeat = null;
      }}
    >
      ${this.mergeError ? html`<sl-alert open variant="danger">${this.mergeError}</sl-alert>` : nothing}
      ${
        this.preview
          ? html`
              <strong>Keep this login</strong>
              <p>${this.preview.keep.name}</p>
              <strong
                >Retire ${this.preview.retire.length}
                ${this.preview.retire.length === 1 ? 'login' : 'logins'}</strong
              >
              <ul>
                ${this.preview.retire.map(
                  (login) =>
                    html`<li>
                      ${login.name}
                      <div class="muted">
                        Models:
                        ${login.models.map((m) => m.name).join(', ') || 'None'}
                      </div>
                      <div class="muted">
                        Agents:
                        ${login.agents.map((a) => a.name).join(', ') || 'None'}
                      </div>
                    </li>`
                )}
              </ul>
              <p>
                The listed models will use the kept login. Unused retired logins
                will be deleted.
              </p>
            `
          : this.mergeError
            ? nothing
            : isNewConsole()
              ? html`<sl-skeleton
                  aria-label="Loading merge preview"
                ></sl-skeleton>`
              : html`<sl-spinner
                  aria-label="Loading merge preview"
                ></sl-spinner>`
      }
      <sl-button
        data-merge-cancel
        slot="footer"
        ?disabled=${this.applying}
        @click=${() => {
          this.mergeSeat = null;
        }}
        >Cancel</sl-button
      >
      <sl-button
        data-merge-apply
        slot="footer"
        variant="primary"
        ?loading=${this.applying}
        ?disabled=${!this.preview?.retire.length || this.applying}
        @click=${this.applyMerge}
        >Merge logins</sl-button
      >
    </sl-dialog>`;
  }

  private renderWindow(window: SubscriptionQuotaWindow, latestSource?: string) {
    const label = html`<span class="window-label" title=${window.key}
      >${window.label}</span
    >`;
    if (window.state === 'reset') {
      return html`<div class="window" data-window=${window.key}>
        <div class="window-line">${label}</div>
        <div class="muted">
          Reset on ${formatAbsoluteTime(window.resets_at)}. No reading since.
        </div>
      </div>`;
    }
    const tone = windowTone(window);
    const used = window.used_percent;
    const width = Math.max(0, Math.min(100, used ?? 0));
    const source = window.source || latestSource;
    return html`
      <div class="window" data-window=${window.key}>
        <div class="window-line">
          ${label}
          <span>${used === null ? '—' : `${Math.round(used)}% used`}</span>
        </div>
        <div
          class="meter ${tone}"
          role="meter"
          aria-label="${window.label} window used"
          aria-valuemin="0"
          aria-valuemax="100"
          aria-valuenow=${used ?? 0}
        >
          <span style="width: ${width}%"></span>
        </div>
        ${
          window.observed_at
            ? html`<div
                class="muted"
                title=${formatAbsoluteTime(window.observed_at)}
              >
                ${window.state === 'stale' ? 'Stale · read' : 'Read'}
                ${formatRelativeTime(window.observed_at)}${
                  source ? ` · ${SOURCE_LABELS[source] ?? source}` : ''
                }
              </div>`
            : nothing
        }
        ${
          window.resets_at
            ? html`<div
                class="muted"
                title=${formatAbsoluteTime(window.resets_at)}
              >
                Resets ${formatFutureRelativeTime(window.resets_at)}
              </div>`
            : nothing
        }
      </div>
    `;
  }

  private renderQuota(row: SubscriptionRow) {
    const quota = row.quota;
    if (!quota) {
      if (row.is_idle) return html`<span class="muted">—</span>`;
      return html`<span class="muted"
        >No quota reported yet. It appears after the next request this login
        makes through the gateway.</span
      >`;
    }
    return this.renderWindows(quota.windows, quota.source);
  }

  private renderWindows(
    windows: SubscriptionQuotaWindow[],
    latestSource?: string
  ) {
    if (windows.length === 0) {
      return html`<span class="muted"
        >The provider sent no usage windows on the last response.</span
      >`;
    }
    return html`<div class="windows">
      ${windows.map((w) => this.renderWindow(w, latestSource))}
    </div>`;
  }

  private renderUsedBy(row: SubscriptionRow) {
    const agents = isNewConsole() ? row.agents : row.agents.slice(0, 4);
    const extra = row.agents.length - agents.length;
    return html`<div class="stack">
      ${agents.map(
        (agent) =>
          html`<span
            >${agent.name}${
              agent.hostname
                ? html` <span class="muted">· ${agent.hostname}</span>`
                : nothing
            }</span
          >`
      )}
      ${extra > 0 ? html`<span class="muted">+${extra} more</span>` : nothing}
      ${
        row.agents.length === 0
          ? html`<span class="muted">No enrolled agent</span>`
          : nothing
      }
      ${isNewConsole() && row.models.length ? html`<span>${row.models.map((m) => m.name).join(', ')}</span>` : nothing}
      <span class="muted" title=${row.models.map((m) => m.name).join('\n')}
        >${row.models.length} model${row.models.length === 1 ? '' : 's'}</span
      >
    </div>`;
  }

  private renderSeatOwner(seat: ProviderSubscriptionSeat) {
    return html`<div class="stack">
      <span>${seat.assigned_user?.name ?? 'Unassigned'}</span>
      ${seat.email ? html`<span class="muted seat-email">${seat.email}</span>` : nothing}
      ${
        this.canMerge && seat.login_ids.length > 1
          ? html`<sl-button
              data-merge-seat
              size="small"
              @click=${() => this.previewMerge(seat.id)}
              >Merge logins</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  private renderReading(
    reading?: { observed_at: string; source?: string } | null
  ) {
    if (!reading) return html`<span class="muted">—</span>`;
    return html`<div class="stack">
      <span title=${formatAbsoluteTime(reading.observed_at)}
        >${formatRelativeTime(reading.observed_at)}</span
      >
      ${reading.source ? html`<span class="muted">${SOURCE_LABELS[reading.source] ?? reading.source}</span>` : nothing}
    </div>`;
  }

  private renderSeatWithoutLogin(seat: ProviderSubscriptionSeat) {
    const windows = seat.windows ?? [];
    const latest = windows.reduce<SubscriptionQuotaWindow | undefined>(
      (last, w) =>
        !last || Date.parse(w.observed_at) > Date.parse(last.observed_at)
          ? w
          : last,
      undefined
    );
    const unrouted = seat.usage_status === 'no_usage_routed';
    const devices = seat.device_count ?? 0;
    return html`<tr data-seat=${seat.id}>
      <td>
        ${
          seat.source === 'claude_org'
            ? html`<div class="stack">
                <span>Claude organization seat</span>
                <span class="muted"
                  >${`${devices} enrolled ${devices === 1 ? 'device' : 'devices'}`}</span
                >
              </div>`
            : 'Provider seat'
        }
      </td>
      <td data-label="Used by"><span class="muted">—</span></td>
      <td data-label="Owner" class="owner">${this.renderSeatOwner(seat)}</td>
      <td data-label="Quota windows">
        ${
          unrouted
            ? html`<sl-badge
                class="chip"
                variant="neutral"
                pill
                data-no-usage-routed
                title="Model routing is off for this seat, so the gateway sees none of its usage."
                >No usage routed</sl-badge
              >`
            : windows.length
              ? this.renderWindows(windows, latest?.source)
              : html`<span class="muted">No quota reported yet.</span>`
        }
      </td>
      <td data-label="Last updated">${this.renderReading(latest)}</td>
    </tr>`;
  }

  private renderRow(
    row: SubscriptionRow,
    seat?: ProviderSubscriptionSeat,
    first = true
  ) {
    const quota = row.quota;
    const owners = row.owners.map((o) => o.name).join(', ');
    return html`
      <tr data-subscription=${row.id}>
        <td>
          <div class="stack">
            ${
              seat
                ? html`<span>${row.models[0]?.name ?? 'Stored login'}</span>`
                : html`<strong>${row.provider_label}</strong
                    ><span class="muted"
                      >${row.plan ?? 'Plan not reported'}</span
                    >`
            }
            ${
              row.is_idle
                ? html`<sl-badge class="chip" variant="neutral" pill
                    >No traffic for ${row.idle_days} days</sl-badge
                  >`
                : nothing
            }
            ${
              needsSignIn(row)
                ? html`<sl-badge class="chip" variant="danger" pill
                    >Needs sign-in again</sl-badge
                  >`
                : nothing
            }
            ${this.renderSignIn(row)}
          </div>
        </td>
        <td data-label="Used by">${this.renderUsedBy(row)}</td>
        ${
          seat
            ? first
              ? html`<td
                  data-label="Owner"
                  class="owner"
                  rowspan=${seat.login_ids.length}
                >
                  ${this.renderSeatOwner(seat)}
                </td>`
              : nothing
            : html`<td data-label="Owner" class="owner">
                ${owners || html`<span class="muted">${quota?.last_user_name ? `Last used by ${quota.last_user_name}` : 'Unknown'}</span>`}
              </td>`
        }
        <td data-label="Quota windows">${this.renderQuota(row)}</td>
        <td data-label="Last updated">${this.renderReading(quota)}</td>
      </tr>
    `;
  }

  private renderGroups(data: SubscriptionListResponse) {
    if (!data.provider_subscriptions) {
      return html`<tbody>
        ${data.subscriptions.map((row) => this.renderRow(row))}
      </tbody>`;
    }
    const rows = new Map(data.subscriptions.map((row) => [row.id, row]));
    const rank = new Map(data.subscriptions.map((row, i) => [row.id, i]));
    const seatRank = (seat: ProviderSubscriptionSeat) =>
      seat.login_ids.reduce(
        (best, id) => Math.min(best, rank.get(id) ?? Infinity),
        Infinity
      );
    const groupRank = (group: ProviderSubscription) =>
      group.seats.reduce(
        (best, seat) => Math.min(best, seatRank(seat)),
        Infinity
      );
    return [...data.provider_subscriptions]
      .sort((a, b) => groupRank(a) - groupRank(b))
      .map(
        (group) =>
          html` <tbody>
            <tr data-group=${group.id}>
              <th
                class="group-heading"
                scope="rowgroup"
                colspan="5"
                title=${group.unresolved_reason ?? ''}
              >
                ${group.provider_label} ·
                ${group.unresolved_reason ? 'Identity not resolved' : (group.plan_label ?? 'Plan not known')}
                <span class="muted"
                  >${group.seats.length}
                  ${group.seats.length === 1 ? 'seat' : 'seats'}</span
                >
              </th>
            </tr>
            ${[...group.seats]
              .sort((a, b) => seatRank(a) - seatRank(b))
              .map((seat) => {
                if (!seat.login_ids.length)
                  return this.renderSeatWithoutLogin(seat);
                return [...seat.login_ids]
                  .sort(
                    (a, b) =>
                      (rank.get(a) ?? Infinity) - (rank.get(b) ?? Infinity)
                  )
                  .map((id, i) => {
                    const row = rows.get(id);
                    return row ? this.renderRow(row, seat, i === 0) : nothing;
                  });
              })}
          </tbody>`
      );
  }

  private noteLink(note: SubscriptionProviderNote): unknown {
    return note.href
      ? html`<a href=${note.href}>${note.href_label ?? 'Open'}</a>`
      : nothing;
  }

  private renderProviderNotes(providers: SubscriptionProviderNote[]) {
    return html`
      <sl-card class="provider-notes">
        <div slot="header" class="card-title">What each provider reports</div>
        <dl>
          ${providers.map(
            (p) => html`
              <dt data-provider=${p.provider}>
                ${p.label}
                ${
                  p.tracked
                    ? html`<sl-badge class="chip" variant="neutral" pill
                        >${p.subscriptions}
                        login${p.subscriptions === 1 ? '' : 's'}${isNewConsole() ? ' shown' : ''}</sl-badge
                      >`
                    : html`<sl-badge class="chip" variant="neutral" pill
                        >Quota unavailable</sl-badge
                      >`
                }
              </dt>
              <dd class="muted">${p.note} ${this.noteLink(p)}</dd>
            `
          )}
        </dl>
      </sl-card>
    `;
  }

  @state() private opened = '';

  /** The window closest to its limit, so a closed row says how full it is. */
  private renderFullest({ seat, logins }: SeatRow): unknown {
    const windows = logins.length
      ? logins.flatMap((login) => login.quota?.windows ?? [])
      : seat.usage_status === 'no_usage_routed'
        ? []
        : (seat.windows ?? []);
    const [top] = windows
      .filter((w) => w.state !== 'reset' && w.used_percent != null)
      .sort((a, b) => b.used_percent! - a.used_percent!);
    if (!top) return nothing;
    const tone = windowTone(top);
    // The list draws its rows in its own shadow root, so the tint is inline.
    const colour =
      tone === 'neutral' ? 'inherit' : `var(--sl-color-${tone}-700)`;
    return html`<br /><span class="fullest ${tone}" style="color: ${colour}"
        >${top.label}: ${Math.round(top.used_percent!)}%
        used${top.state === 'stale' ? ' · stale' : ''}</span
      >`;
  }

  private renderSeat(row: SeatRow) {
    const { id, group, seat, logins } = row;
    const active = logins.filter((login) => !needsSignIn(login)).length;
    const title =
      seat.email ||
      seat.assigned_user?.name ||
      group.plan_label ||
      group.provider_label;
    const loginLabel =
      logins.length === 1
        ? active
          ? 'Active login'
          : 'Needs sign-in'
        : active + ' of ' + logins.length + ' active logins';
    return html`<details
      .open=${this.opened === id}
      @toggle=${(event: Event) => {
        if ((event.target as HTMLDetailsElement).open) this.opened = id;
        else if (this.opened === id) this.opened = '';
      }}
    >
      <summary class="entry">
        <strong>${title}</strong>
        ${
          seat.usage_status === 'no_usage_routed'
            ? settingsBadge('No usage routed', 'neutral')
            : seat.identity_source === 'none'
              ? settingsBadge('Unresolved', 'warning')
              : !logins.length
                ? settingsBadge('No login', 'neutral')
                : settingsBadge(
                    loginLabel,
                    active === logins.length ? 'success' : 'warning'
                  )
        }
        <small
          >${group.provider_label} ·
          ${title === seat.assigned_user?.name ? group.plan_label || 'Plan unknown' : (seat.assigned_user?.name ?? 'Unassigned')}${this.renderFullest(row)}</small
        >
      </summary>
      ${disclose(
        this.opened === id,
        () =>
          html`<div class="entry-body">
            ${this.renderSeatOwner(seat)}
            <p>
              ${group.plan_label || 'Plan not known'} ·
              ${group.owner?.name || 'No plan owner'} · Identity from
              ${seat.identity_source.replace(/_/g, ' ')}
            </p>
            ${group.unresolved_reason ? html`<p>${group.unresolved_reason}</p>` : nothing}
            ${seat.source === 'claude_org' ? html`<p>${seat.device_count} enrolled devices · <a href="/console/settings/account/claude-organization">Claude organization</a></p>` : nothing}
            ${!logins.length && seat.usage_status !== 'no_usage_routed' ? this.renderWindows(seat.windows ?? []) : nothing}
            ${logins.map(
              (login) =>
                html`<section>
                  <strong
                    >${login.models[0]?.name || 'Stored login'} ·
                    ${needsSignIn(login) ? 'Needs sign-in again' : 'Active'}</strong
                  >
                  ${this.renderSignIn(login)}
                  ${login.is_idle ? html`<p>No traffic for ${login.idle_days} days</p>` : nothing}
                  <p>
                    Used by
                    ${login.owners.map((owner) => owner.name).join(', ') || login.quota?.last_user_name || 'Unknown'}
                  </p>
                  ${this.renderUsedBy(login)}
                  <p>Quota windows</p>
                  ${this.renderQuota(login)} ${this.renderReading(login.quota)}
                </section>`
            )}
          </div>`
      )}
    </details>`;
  }

  @state() private editor?: SubscriptionEditor;
  @state() private canManage = false;
  private overview?: SubscriptionOverview;
  private vacant: ProviderSubscription[] = [];

  private async saved(): Promise<void> {
    this.editor = undefined;
    this.search = '';
    currentConsoleSession()?.cache.invalidate(
      'seats',
      'seats.count',
      'spend.series',
      'spend.groups',
      'spend.groups.count',
      'spend.attention'
    );
    await this.load();
  }

  private renderCards(data: SubscriptionListResponse) {
    const overview = data.overview!;
    const logins = new Map(data.subscriptions.map((row) => [row.id, row]));
    const rank = { active: 0, scheduled: 1, ended: 2 };
    const groups = [...(data.provider_subscriptions ?? [])].sort(
      (a, b) => rank[subscriptionState(a)] - rank[subscriptionState(b)]
    );
    const pager = this.pager;
    const card = (group: ProviderSubscription) =>
      html`<subscription-card
        class="subscription-card"
        .group=${group}
        .logins=${logins}
        .manage=${this.canManage}
        .merge=${this.canMerge}
        .signIn=${this.canSignIn}
        @edit=${(e: CustomEvent<SubscriptionEditor>) => {
          this.editor = e.detail;
        }}
        @merge=${(e: CustomEvent<string>) => this.previewMerge(e.detail)}
      ></subscription-card>`;
    const more =
      pager?.hasMore &&
      (!pager.count ||
        pager.countFailed ||
        pager.count.matched > pager.rows.length);
    return html`
      <div class="summary-line">
        <div role="status">
          <strong
            >${overview.active}
            ${overview.active === 1 ? 'subscription' : 'subscriptions'}</strong
          >
          · ${overview.seats} ${overview.seats === 1 ? 'seat' : 'seats'}
          ${Object.entries(overview.monthly).map(([currency, value]) => html` · <strong>${subscriptionMoney(value, currency)}</strong> ${Object.keys(overview.monthly).length > 1 ? currency : ''} per month`)}
          ${overview.unpriced ? html` · <span class="missing">${overview.unpriced} ${overview.unpriced === 1 ? 'needs' : 'need'} a price</span>` : nothing}
        </div>
        ${
          this.canManage
            ? html`<sl-button
                variant="primary"
                data-add
                @click=${() => {
                  this.editor = { kind: 'subscription' };
                }}
                >Add subscription</sl-button
              >`
            : nothing
        }
      </div>
      ${pager?.pageFailed || pager?.countFailed ? html`<p role="alert">Could not refresh subscriptions. <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
      ${
        pager && !pager.ready
          ? html`<sl-skeleton aria-label="Loading subscriptions"></sl-skeleton>`
          : !groups.length
            ? html`<div class="empty-state">
                ${this.search ? 'No matching seats. Change the filter to try again.' : 'No subscriptions yet. They appear when an agent signs in through Preloop, or add one by hand.'}
                ${
                  !this.search && overview.parent?.count
                    ? html`<p>
                        Subscriptions are kept per account.
                        <button
                          class="switch"
                          @click=${() => window.dispatchEvent(new Event('open-account-switcher'))}
                        >
                          ${overview.parent.name} has ${overview.parent.count}.
                        </button>
                      </p>`
                    : nothing
                }
              </div>`
            : pager && groups.length > 10
              ? html`<settings-window
                  remember
                  label="subscriptions"
                  .rows=${groups}
                  .present=${(group: ProviderSubscription) => ({ id: group.id, content: card(group) })}
                  .fetching=${pager.loading}
                  .more=${more}
                  @load-more=${() => pager.loadMore()}
                ></settings-window>`
              : html`${repeat(groups, (g) => g.id, card)}${more ? html`<sl-button ?loading=${pager?.loading} @click=${() => pager?.loadMore()}>Load more seats</sl-button>` : nothing}`
      }
      ${pager?.count && pager.count.total ? html`<div class="muted">${pager.rows.length} of ${pager.count.matched} seats shown${pager.count.matched !== pager.count.total ? ' · ' + pager.count.total + ' total' : ''}</div>` : nothing}
      <details class="provider-notes">
        <summary>What Preloop can see</summary>
        <dl>
          ${data.providers.map(
            (p) =>
              html`<dt>${p.label}</dt>
                <dd class="muted">
                  ${p.tracked ? 'Identity and plan come from sign-in or the provider profile.' : 'Enter identity and plan by hand.'}
                  ${p.note} ${this.noteLink(p)} Prices come from the dated
                  catalog or your entries.
                </dd>`
          )}
        </dl>
      </details>
      ${
        this.editor
          ? html`<subscription-edit-dialog
              .target=${this.editor}
              @dismiss=${() => {
                this.editor = undefined;
              }}
              @saved=${this.saved}
            ></subscription-edit-dialog>`
          : nothing
      }
    `;
  }

  private pagedCards(rows: SeatRow[]): SubscriptionListResponse {
    const grouped = new Map<string, ProviderSubscription>();
    for (const { group, seat } of rows) {
      if (!grouped.has(group.id))
        grouped.set(group.id, { ...group, seats: [] });
      grouped.get(group.id)!.seats.push(seat);
    }
    return {
      overview: this.overview,
      subscriptions: rows.flatMap((row) => row.logins),
      provider_subscriptions: [
        ...this.vacant.filter((plan) =>
          [plan.provider, plan.provider_label, plan.plan_label]
            .join(' ')
            .toLowerCase()
            .includes(this.search.trim().toLowerCase())
        ),
        ...grouped.values(),
      ],
      providers: this.providers ?? [],
    };
  }

  private renderDirectory() {
    const rows = this.pager?.rows ?? [];
    const providers = this.providers?.map((provider) => ({
      ...provider,
      subscriptions: rows.reduce(
        (sum, row) =>
          sum +
          row.logins.filter((login) => login.provider === provider.provider)
            .length,
        0
      ),
    }));
    return html`
      <div class="settings-controls">
        <input
          type="search"
          aria-label="Filter by provider, seat or owner"
          maxlength="200"
          placeholder="Provider, seat or owner"
          .value=${this.search}
          @input=${(event: Event) => {
            this.search = (event.target as HTMLInputElement).value;
            this.opened = '';
            window.clearTimeout(this.searchTimer);
            this.searchTimer = window.setTimeout(() => void this.load(), 200);
          }}
        />
        ${pinControl('subscriptions', {})}
        ${
          this.search
            ? html`<sl-button
                size="small"
                @click=${() => {
                  this.search = '';
                  void this.load();
                }}
                >Clear filters</sl-button
              >`
            : nothing
        }
      </div>
      ${
        this.error
          ? html`<p role="alert">${this.error}</p>`
          : this.overview
            ? this.renderCards(this.pagedCards(rows))
            : settingsRows(
                this.pager,
                'seats',
                this.search
                  ? 'No matching seats.'
                  : 'No subscription logins yet. Sign in to Claude Code or Codex through Preloop.',
                (row) => this.renderSeat(row)
              )
      }
      ${providers && !this.overview ? this.renderProviderNotes(providers) : nothing}
    `;
  }

  render() {
    return html`
      <view-header
        headerText="Subscriptions"
        description="Provider plans, seats and remaining quota. Manage your Preloop subscription under Plan."
      ></view-header>
      ${this.renderMergeDialog()}
      ${
        isNewConsole()
          ? this.renderDirectory()
          : html`
              <div class="column-layout">
                <div class="main-column">
                  ${
                    this.error
                      ? html`<sl-alert variant="danger" open role="alert">
                          ${this.data ? 'Could not refresh provider subscriptions. Showing previous readings.' : 'Provider subscriptions unavailable.'}
                          ${this.error}
                          <sl-button
                            size="small"
                            ?loading=${this.loading}
                            @click=${this.load}
                            >Try again</sl-button
                          >
                        </sl-alert>`
                      : nothing
                  }
                  ${
                    this.loading && !this.data
                      ? isNewConsole()
                        ? html`<div role="status" aria-label="Loading settings">
                            <sl-skeleton></sl-skeleton
                            ><sl-skeleton></sl-skeleton
                            ><sl-skeleton></sl-skeleton>
                          </div>`
                        : html`<div class="empty-state">
                            <sl-spinner></sl-spinner>
                          </div>`
                      : nothing
                  }
                  ${
                    this.data?.overview
                      ? this.renderCards(this.data)
                      : this.data
                        ? html`
                            <sl-card class="table-card">
                              ${
                                this.data.subscriptions.length === 0 &&
                                !this.data.provider_subscriptions?.length
                                  ? html`<div class="empty-state">
                                      ${this.search ? 'No matching seats. Change the filter to try again.' : 'No subscription logins yet. Sign in to Claude Code or Codex through Preloop and they appear here.'}
                                    </div>`
                                  : html`<table class="styled-table">
                                      <thead>
                                        <tr>
                                          <th>
                                            ${this.data.provider_subscriptions ? 'Login' : 'Subscription'}
                                          </th>
                                          <th>Used by</th>
                                          <th>Owner</th>
                                          <th>Quota windows</th>
                                          <th>Last updated</th>
                                        </tr>
                                      </thead>
                                      ${this.renderGroups(this.data)}
                                    </table>`
                              }
                            </sl-card>
                            ${this.renderProviderNotes(this.data.providers)}
                          `
                        : nothing
                  }
                </div>
              </div>
            `
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'subscriptions-view': SubscriptionsView;
  }
}
