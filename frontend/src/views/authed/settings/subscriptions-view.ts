import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import type { ConsoleCount } from '../../../console-paging';
import { REST_API_PREFIX } from '../../../api-path';
import { settingsStyles } from './settings-sections';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isNewConsole } from '../../../utils/console-preferences';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  fetchWithAuth,
  getSubscriptions,
  getUserProfile,
  hasPermission,
  mergeSubscriptionLogins,
  type SubscriptionMergePlan,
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

/** Statuses the providers send when a window is close to or at its limit. */
const WARNING_STATUSES = new Set(['allowed_warning', 'warning']);
const LIMITED_STATUSES = new Set(['rejected', 'blocked', 'exceeded']);

const SOURCE_LABELS: Record<string, string> = {
  gateway_headers: 'Gateway headers',
  device: 'Device',
  provider_api: 'Provider API',
  derived: 'Derived',
};

/** Tone of one window's meter and chip, per DESIGN.md "Colour, semantically". */
export function windowTone(
  window: Pick<SubscriptionQuotaWindow, 'status' | 'used_percent'>
): 'neutral' | 'warning' | 'danger' {
  const status = (window.status ?? '').toLowerCase();
  if (LIMITED_STATUSES.has(status) || (window.used_percent ?? 0) >= 100) {
    return 'danger';
  }
  if (WARNING_STATUSES.has(status) || (window.used_percent ?? 0) >= 80) {
    return 'warning';
  }
  return 'neutral';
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
  @state() private mergeSeat: string | null = null;
  @state() private preview: SubscriptionMergePlan | null = null;
  @state() private applying = false;
  @state() private mergeError = '';

  static styles = [
    settingsStyles,
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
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

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
    void getUserProfile()
      .then((profile) => {
        this.canMerge =
          hasPermission(profile.permissions, 'manage_agents') &&
          hasPermission(profile.permissions, 'manage_budgets');
      })
      .catch(() => {
        this.canMerge = false;
      });
  }

  @state() private search = '';
  @state() private offset = 0;
  @state() private count?: ConsoleCount;
  private readonly limit = 25;
  private release?: () => void;
  private controller?: AbortController;

  private clear = (): void => {
    this.release?.();
    this.controller?.abort();
    this.mergeSeat = this.preview = this.data = null;
    this.count = undefined;
  };

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const session = await consoleSessionReady();
    if (!this.isConnected) return;
    this.loading = true;
    if (session?.enabled) {
      this.clear();
      this.error = null;
      this.release = session.cache.onDispose(this.clear);
      const { signal } = (this.controller = new AbortController());
      const filters = { q: this.search.trim() };
      const url = REST_API_PREFIX + '/account/subscriptions/seats';
      const load = async <T>(path: string): Promise<T> => {
        const result = await fetchWithAuth(url + path, { signal });
        if (!result.ok) throw Error();
        return result.json();
      };
      const query = new URLSearchParams(filters);
      const page = session.cache.read(
        { resource: 'seats', filters, cursor: String(this.offset) },
        () =>
          load<SubscriptionListResponse>(
            '?' + query + '&limit=' + this.limit + '&offset=' + this.offset
          ),
        signal
      );
      const count = session.cache.read(
        { resource: 'seats.count', filters },
        () => load<ConsoleCount>('/count?' + query),
        signal
      );
      this.data = page.hit?.value ?? null;
      this.count = count.hit?.value;
      void count.refresh.then(
        (value) => {
          if (!signal.aborted) this.count = value;
        },
        () => {
          if (!signal.aborted) this.error = 'Cannot verify the seat count.';
        }
      );
      try {
        const data = await page.refresh;
        if (!signal.aborted) this.data = data;
      } catch {
        if (!signal.aborted) {
          session.cache.invalidate('seats', 'seats.count');
          this.data = null;
          this.error = 'Could not load seats. Check access and try again.';
        }
      } finally {
        if (!signal.aborted) this.loading = false;
      }
      return;
    }
    try {
      this.data = await getSubscriptions();
      this.error = null;
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Failed to load subscriptions';
    } finally {
      this.loading = false;
    }
  }

  private async previewMerge(seatId: string): Promise<void> {
    this.mergeSeat = seatId;
    this.preview = null;
    this.mergeError = '';
    try {
      const plan = await mergeSubscriptionLogins(seatId);
      if (this.mergeSeat === seatId) this.preview = plan;
    } catch (error) {
      if (this.mergeSeat === seatId)
        this.mergeError =
          error instanceof Error
            ? error.message
            : 'Could not preview the merge.';
    }
  }

  private async applyMerge(): Promise<void> {
    if (!this.preview || !this.mergeSeat || this.applying) return;
    this.applying = true;
    try {
      await mergeSubscriptionLogins(this.mergeSeat, this.preview);
      this.mergeSeat = null;
      currentConsoleSession()?.cache.invalidate('seats', 'seats.count');
      await this.load();
    } catch (error) {
      this.preview = null;
      this.mergeError =
        error instanceof Error
          ? error.message
          : 'The merge could not be completed.';
    } finally {
      this.applying = false;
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
            : html`<sl-spinner aria-label="Loading merge preview"></sl-spinner>`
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
    const agents = row.agents.slice(0, 4);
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
              row.credential_status !== 'active'
                ? html`<sl-badge class="chip" variant="danger" pill
                    >Needs sign-in again</sl-badge
                  >`
                : nothing
            }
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
                        login${p.subscriptions === 1 ? '' : 's'}${isNewConsole() ? ' on this page' : ''}</sl-badge
                      >`
                    : html`<sl-badge class="chip" variant="neutral" pill
                        >Not trackable</sl-badge
                      >`
                }
              </dt>
              <dd class="muted">${p.note}</dd>
            `
          )}
        </dl>
      </sl-card>
    `;
  }

  render() {
    return html`
      <view-header
        headerText="Subscriptions"
        description="Provider logins and usage limits. Manage your Preloop subscription under Plan."
      ></view-header>
      ${this.renderMergeDialog()}
      <div class="column-layout">
        <div class="main-column">
          ${
            isNewConsole()
              ? html`<div class="settings-controls">
                  <input
                    type="search"
                    aria-label="Filter by provider, seat or owner"
                    maxlength="200"
                    placeholder="Provider, seat or owner"
                    .value=${this.search}
                    @input=${(event: Event) => {
                      this.search = (event.target as HTMLInputElement).value;
                      this.offset = 0;
                      void this.load();
                    }}
                  />
                  <span class="settings-meta" aria-live="polite"
                    >${this.count ? this.count.matched + ' of ' + this.count.total + ' seats' : ''}</span
                  >
                  <sl-button
                    size="small"
                    ?disabled=${!this.offset}
                    @click=${() => {
                      this.offset = Math.max(0, this.offset - this.limit);
                      void this.load();
                    }}
                    >Previous</sl-button
                  >
                  <sl-button
                    size="small"
                    ?disabled=${!this.count || this.offset + this.limit >= this.count.matched}
                    @click=${() => {
                      this.offset += this.limit;
                      void this.load();
                    }}
                    >Next</sl-button
                  >
                </div>`
              : nothing
          }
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
                    <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton
                    ><sl-skeleton></sl-skeleton>
                  </div>`
                : html`<div class="empty-state"><sl-spinner></sl-spinner></div>`
              : nothing
          }
          ${
            this.data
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
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'subscriptions-view': SubscriptionsView;
  }
}
