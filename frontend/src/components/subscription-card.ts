import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type {
  ProviderSubscription,
  ProviderSubscriptionSeat,
  SubscriptionEditor,
  SubscriptionQuotaWindow,
  SubscriptionRow,
} from '../api';
import {
  formatAbsoluteTime,
  formatFutureRelativeTime,
  formatRelativeTime,
} from '../utils/date';
import { agentRestoreCommand } from './agent-remove-dialog';
import './codex-sign-in';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

/** Whether a login stopped working and waits for a person. */
export function needsSignIn(
  row: Pick<SubscriptionRow, 'credential_status' | 'sign_in'>
): boolean {
  return row.sign_in === 'required' || row.credential_status !== 'active';
}

/** Statuses the providers send when a window is close to or at its limit. */
const WARNING_STATUSES = new Set(['allowed_warning', 'warning']);
const LIMITED_STATUSES = new Set(['rejected', 'blocked', 'exceeded']);

export const SOURCE_LABELS: Record<string, string> = {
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

export function subscriptionMoney(amount: string, currency: string): string {
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Number(amount));
}

export function subscriptionState(
  group: ProviderSubscription
): 'active' | 'ended' | 'scheduled' {
  const today = new Date().toISOString().slice(0, 10);
  if (group.ended_on && group.ended_on < today) return 'ended';
  if (group.started_on && group.started_on > today) return 'scheduled';
  return 'active';
}

@customElement('subscription-card')
export class SubscriptionCard extends LitElement {
  @property({ attribute: false }) group!: ProviderSubscription;
  @property({ attribute: false }) logins!: Map<string, SubscriptionRow>;
  @property({ type: Boolean }) manage = false;
  @property({ type: Boolean }) merge = false;
  /** This person may sign a Codex login in again. */
  @property({ type: Boolean }) signIn = false;
  @state() private handBack?: SubscriptionRow;

  static styles = [
    css`
      dialog {
        width: min(28rem, 80vw);
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--console-card-radius, 12px);
        padding: 24px;
        color: inherit;
        background: var(--console-surface-raised, var(--sl-color-neutral-0));
      }
      dialog::backdrop {
        background: rgb(0 0 0 / 55%);
      }
      code {
        display: block;
        padding: 12px;
        background: var(--sl-color-neutral-100);
        user-select: all;
        overflow-wrap: anywhere;
      }
      :host {
        display: block;
        min-width: 0;
        margin-block: var(--sl-spacing-medium);
        font-size: var(--console-text-body, 14px);
        line-height: 1.5;
        overflow-wrap: anywhere;
        white-space: normal;
      }
      article {
        background: var(--console-surface-card, var(--sl-color-neutral-0));
        border-radius: var(--console-card-radius, 12px);
        border: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
        container-type: inline-size;
      }
      header,
      .login,
      .line,
      .tools {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      header,
      .login {
        gap: 16px;
        justify-content: space-between;
      }
      header,
      .vacant {
        padding: 16px 20px;
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title, 17px);
        font-weight: 600;
        line-height: 1.35;
      }
      .title {
        flex: 1;
        min-width: min(100%, 240px);
      }
      .meta,
      .seat-grid.labels {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }
      .price {
        text-align: end;
        font-variant-numeric: tabular-nums;
      }
      .seat-grid {
        display: grid;
        grid-template-columns:
          minmax(0, 1.15fr) minmax(0, 1fr) minmax(0, 2fr)
          minmax(0, 1fr);
        align-items: start;
        gap: 20px;
        padding: 16px 20px;
      }
      .seat-grid.labels {
        padding-block: 8px;
        background: var(--sl-color-neutral-50);
        font-weight: 600;
      }
      .seat-grid,
      .login,
      .vacant {
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
      }
      .seat-grid > div {
        min-width: 0;
      }
      .window + .window {
        margin-top: 12px;
      }
      .window .line {
        justify-content: space-between;
        font-size: var(--console-text-meta, 13px);
        font-variant-numeric: tabular-nums;
      }
      .meter {
        margin-block: 5px;
        border-radius: 4px;
        height: 6px;
        overflow: hidden;
        background: var(--sl-color-neutral-200);
      }
      .meter span {
        display: block;
        height: 100%;
        background: var(--sl-color-primary-600);
      }
      .meter.warning span {
        background: var(--sl-color-warning-600);
      }
      .meter.danger span {
        background: var(--sl-color-danger-600);
      }
      .stale {
        color: var(--sl-color-warning-700);
      }
      .stale + codex-sign-in {
        margin-top: 6px;
      }
      details {
        padding: 0 20px 14px;
      }
      summary,
      button,
      a {
        cursor: pointer;
        color: var(--console-link-color, var(--sl-color-primary-700));
        font: inherit;
      }
      button {
        padding: 0;
        background: none;
        border: none;
        text-align: left;
        min-height: 28px;
      }
      summary {
        width: fit-content;
      }
      .login {
        padding: 12px 0;
      }
      .login:first-of-type {
        margin-top: 8px;
      }
      @container (max-width:720px) {
        .seat-grid.labels {
          display: none;
        }
        .seat-grid {
          grid-template-columns: 1fr;
          gap: 12px;
        }
        .seat-grid > div::before {
          content: attr(data-label);
          display: block;
          font-weight: 600;
          font-size: 13px;
          margin-bottom: 4px;
        }
        .price {
          text-align: start;
        }
        button,
        summary {
          min-height: 44px;
        }
      }
    `,
  ];

  private edit(seat?: ProviderSubscriptionSeat, add = false): void {
    const detail: SubscriptionEditor =
      seat || add
        ? { kind: 'seat', group: this.group, seat }
        : { kind: 'subscription', group: this.group };
    this.dispatchEvent(new CustomEvent('edit', { detail }));
  }

  private renderHeader() {
    const sub = this.group,
      price = sub.price,
      state = subscriptionState(sub);
    const org = sub.origin === 'claude_org';
    const count = sub.seats_seen || sub.seats.length;
    const unpriced = sub.monthly_cost == null;
    const tiered = price?.basis === 'per_seat';
    return html`<header>
      <div class="title">
        <div class="line">
          <h2>
            ${sub.unresolved_reason ? sub.provider_label : sub.plan_label || 'Plan not known'}
          </h2>
          ${sub.unresolved_reason ? html`<sl-badge variant="warning" title=${sub.unresolved_reason}>Identity not resolved</sl-badge>` : nothing}
          ${!org && !sub.plan_label && this.manage ? html`<button @click=${() => this.edit()}>Set plan</button>` : nothing}
          ${state !== 'active' ? html`<sl-badge variant="neutral">${state === 'ended' ? 'Ended' : 'Scheduled'}</sl-badge>` : nothing}
        </div>
        <div class="meta">
          ${sub.provider_label}${sub.unresolved_reason && sub.plan_label ? ' · ' + sub.plan_label : ''}
          ${price ? html` · ${tiered ? 'Per seat' : 'Flat'} ${price.amount != null ? html`${subscriptionMoney(price.amount, price.currency)} (${price.source === 'list' ? 'list price, ' + sub.catalog_date : 'entered'})` : !unpriced ? 'by tier' : nothing} · ${price.billing_period}` : nothing}
          · ${sub.owner ? 'Owner ' + sub.owner.name : 'No plan owner'}
        </div>
        ${sub.started_on || sub.ended_on ? html`<div class="meta">${sub.started_on ? 'From ' + sub.started_on : ''} ${sub.ended_on ? 'Through ' + sub.ended_on : ''}</div>` : nothing}
        ${sub.note ? html`<div class="meta">${sub.note}</div>` : nothing}
      </div>
      <div class="price">
        ${org ? html`<strong>Claude organization</strong>` : unpriced ? html`<strong>Price needed</strong> ${this.manage ? html`<button @click=${() => this.edit()}>Set price</button>` : nothing}` : html`<strong>${subscriptionMoney(sub.monthly_cost!, price?.currency ?? 'USD')}</strong> per month`}
        <div class="meta">
          ${count}${sub.seats_purchased ? ' of ' + sub.seats_purchased : ''}
          ${(sub.seats_purchased ?? count) === 1 ? 'seat' : 'seats'}
        </div>
      </div>
      ${
        this.manage && !org
          ? html`<div class="tools">
              ${tiered || !count ? html`<sl-button size="small" @click=${() => this.edit(undefined, true)}>Add seat</sl-button>` : nothing}
              <sl-button size="small" @click=${() => this.edit()}
                >Edit</sl-button
              >
            </div>`
          : nothing
      }
    </header>`;
  }

  private renderWindow(w: SubscriptionQuotaWindow) {
    if (w.state === 'reset')
      return html`<div class="window" data-window=${w.key}>
        <strong>${w.label}</strong>
        <div class="meta">
          Reset on ${formatAbsoluteTime(w.resets_at)}. No reading since.
        </div>
      </div>`;
    const left =
      w.remaining_percent ??
      (w.used_percent == null ? null : Math.max(0, 100 - w.used_percent));
    const pct = left == null ? null : Math.round(left);
    return html`<div
      class="window"
      data-window=${w.key}
      title=${pct == null ? 'No percentage reported' : pct + '% remaining · ' + (100 - pct) + '% used'}
    >
      <div class="line">
        <strong>${w.label}</strong
        ><span>${pct == null ? 'No percentage reported' : pct + '% left'}</span>
      </div>
      ${pct != null ? html`<div role="meter" aria-label=${w.label + ' remaining'} aria-valuemin="0" aria-valuemax="100" aria-valuenow=${pct} class="meter ${windowTone(w)}"><span style=${'width:' + pct + '%'}></span></div>` : nothing}
      ${w.resets_at ? html`<div class="meta" title=${formatAbsoluteTime(w.resets_at)}>Resets ${formatFutureRelativeTime(w.resets_at)}</div>` : nothing}
    </div>`;
  }

  private renderLogin(row: SubscriptionRow) {
    return html`<div class="login" data-login=${row.id}>
      <div>
        <strong
          >${row.models.map((m) => m.name).join(', ') || 'Stored login'}</strong
        >
        · ${needsSignIn(row) ? 'Needs sign-in again' : 'Active'}
        ${row.stale ? html`<sl-badge variant="warning" title="No traffic or successful refresh for 30 days">Stale</sl-badge>` : nothing}
        <div class="meta">
          Created ${formatAbsoluteTime(row.created_at) || 'unknown'} · Last used
          ${formatAbsoluteTime(row.last_used_at) || 'unknown'}
        </div>
        <div class="meta">
          ${row.agents.map((a) => [a.name, a.hostname].filter(Boolean).join(' · ')).join(', ') || 'No enrolled agent'}
          ·
          ${row.owners.map((o) => o.name).join(', ') || row.quota?.last_user_name || 'Unknown owner'}
        </div>
        ${row.is_idle ? html`<div class="meta">No traffic for ${row.idle_days} days</div>` : nothing}
      </div>
      ${
        this.manage
          ? html`<sl-button
              size="small"
              @click=${() => {
                this.handBack = row;
                void this.updateComplete.then(() =>
                  this.renderRoot.querySelector('dialog')?.showModal()
                );
              }}
              >Remove</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  private renderSeat(seat: ProviderSubscriptionSeat) {
    const sub = this.group;
    const logins = seat.login_ids.flatMap((id) => this.logins.get(id) ?? []);
    const agents = Array.from(
      new Map(
        logins.flatMap((row) =>
          row.agents.map((agent) => [agent.id, agent] as const)
        )
      ).values()
    );
    const windows = seat.windows ?? logins[0]?.quota?.windows ?? [];
    const org = seat.source === 'claude_org';
    const price = seat.price;
    const routed = seat.usage_status !== 'no_usage_routed';
    const missing = ['cursor', 'github_copilot', 'other'].includes(sub.provider)
      ? 'Not available from ' + sub.provider_label
      : 'No quota reported yet. It appears after the next request through the gateway.';
    return html`<section data-seat=${seat.id}>
      <div class="seat-grid">
        <div data-label="Seat">
          <strong>${seat.assigned_user?.name ?? 'Unassigned'}</strong>
          ${seat.email ? html`<div class="meta">${seat.email}</div>` : nothing}
          <div class="meta">
            Identity from ${seat.identity_source.replace(/_/g, ' ')}
          </div>
          ${seat.tier || price?.basis === 'per_seat' ? html`<div class="meta">${seat.tier ?? ''} ${price?.amount != null ? html`${subscriptionMoney(price.amount, price.currency)} (${price.source === 'list' ? 'list price, ' + sub.catalog_date : 'entered'})` : 'Price needed'}</div>` : nothing}
          ${org ? html`<a href="/console/settings/account/claude-organization">Claude organization · ${seat.device_count} enrolled devices</a>` : this.manage ? html`<button @click=${() => this.edit(seat)}>${seat.assigned_user ? 'Edit seat' : 'Assign person'}</button>` : nothing}
        </div>
        <div data-label="Used by">
          ${agents.slice(0, 3).map((a) => html`<div>${a.name}${a.hostname ? html` <span class="meta">· ${a.hostname}</span>` : nothing}</div>`)}
          ${agents.length > 3 ? html`<span class="meta">+${agents.length - 3} more</span>` : !agents.length ? html`<span class="meta">No enrolled agent</span>` : nothing}
          ${logins.some(needsSignIn) ? html`<div class="stale">Needs sign-in again</div>` : nothing}
          ${this.signIn ? logins.filter((row) => row.sign_in).map((row) => html`<codex-sign-in login-id=${row.id}></codex-sign-in>`) : nothing}
        </div>
        <div data-label="Remaining">
          ${!routed ? html`<sl-badge variant="neutral">No usage routed</sl-badge>` : windows.length ? windows.map((w) => this.renderWindow(w)) : html`<span class="meta">${missing}</span>`}
        </div>
        <div data-label="Read">
          ${
            routed && windows.length
              ? windows.map(
                  (w) =>
                    html`<div class="window meta">
                      ${windows.length > 1 ? html`<strong>${w.label}</strong>` : nothing}
                      <div
                        class=${w.state === 'stale' ? 'stale' : ''}
                        title=${formatAbsoluteTime(w.observed_at)}
                      >
                        ${w.state === 'stale' ? 'Stale · read ' : ''}${formatRelativeTime(w.observed_at)}
                      </div>
                      ${SOURCE_LABELS[w.source] ?? w.source}
                    </div>`
                )
              : '—'
          }
        </div>
      </div>
      ${
        logins.length
          ? html`<details>
              <summary>
                ${logins.length} ${logins.length === 1 ? 'login' : 'logins'}
              </summary>
              ${
                logins.length > 1
                  ? html`<p>
                      These logins belong to the same provider account.
                      ${this.merge ? html`<button data-merge-seat @click=${() => this.dispatchEvent(new CustomEvent('merge', { detail: seat.id }))}>Merge logins</button>` : nothing}
                    </p>`
                  : nothing
              }
              ${logins.map((row) => this.renderLogin(row))}
            </details>`
          : nothing
      }
    </section>`;
  }

  private removeDialog(row: SubscriptionRow) {
    const command =
      agentRestoreCommand(
        row.provider === 'anthropic' ? 'claude_code' : 'codex'
      ) + ' --remove-model yes';
    return html`<dialog
      aria-labelledby="handback-title"
      @close=${() => {
        this.handBack = undefined;
      }}
    >
      <h2 id="handback-title">Hand back subscription login</h2>
      <p>
        Run the offboarding command on the enrolled machine before removing the
        agent. Review the affected models and flows there. This restores the
        local configuration and hands the login back.
      </p>
      ${row.agents.map((a) => html`<p>${a.name} ${a.hostname ?? ''}</p>`)}
      <code>${command}</code>
      <form method="dialog"><button>Close</button></form>
    </dialog>`;
  }

  render() {
    return html`<article>
        ${this.renderHeader()}
        ${this.group.seats.length ? html`<div class="seat-grid labels" aria-hidden="true"><span>Seat</span><span>Used by</span><span>Remaining</span><span>Read</span></div>` : html`<div class="vacant meta">No seats assigned yet.</div>`}
        ${this.group.seats.map((seat) => this.renderSeat(seat))}
      </article>
      ${this.handBack ? this.removeDialog(this.handBack) : nothing}`;
  }
}
