import type { ConsolePager } from '../console-paging';
import { settingsRows } from '../views/authed/settings/settings-list';
import { consoleHref } from '../console-route-aliases';
import { roleGuide, roleStyles } from './role-picker';
import { orderedRoles, roleTitle } from '../utils/role-label';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { live } from 'lit/directives/live.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import { cancelInvitation, getFeatures, getRoles } from '../api';
import { claudeOrgApi, parseDomains } from '../services/claude-org-api';
import type {
  ClaudeOrgConnection,
  ClaudeOrgSeat,
  ClaudeOrgConnectionUpdate,
} from '../services/claude-org-api';
import type { Role } from '../types';
import { formatLocalDateTime } from '../utils/date';
import { relativeTime } from '../utils/relative-time';
import consoleStyles from '../styles/console-styles.css?inline';

@customElement('claude-org-seats')
export class ClaudeOrgSeats extends LitElement {
  @property({ attribute: false }) connection!: ClaudeOrgConnection;
  @property({ attribute: false }) seats: ClaudeOrgSeat[] | null = null;
  @property({ attribute: false, hasChanged: () => true }) pager?: ConsolePager<
    ClaudeOrgSeat & { id: string }
  >;
  @property() loadError = '';
  @state() private pending: { id: string; email: string }[] = [];
  @state() private roles: Role[] = [];
  @state() private busy = false;
  @state() private message = '';
  @state() private error = '';
  private pendingRequest = 0;

  protected willUpdate(changed: PropertyValues<this>) {
    if (
      changed.has('connection') &&
      changed.get('connection')?.id !== this.connection.id
    ) {
      this.pending = [];
      this.busy = false;
      this.error = '';
      this.message = '';
      void this.loadRoles(this.connection.id);
    }
    if (
      (this.pager &&
        changed.get('pager') !== this.pager &&
        changed.has('pager')) ||
      (!this.pager && changed.has('seats') && this.seats !== null) ||
      (changed.has('loadError') && this.loadError)
    ) {
      void this.loadPending(this.connection.id);
    }
  }

  private async loadPending(id: string) {
    if (!this.isConnected || this.connection.id !== id) return;
    const request = ++this.pendingRequest;
    try {
      const rows = await claudeOrgApi.pendingSeatInvitations(id);
      if (
        this.isConnected &&
        this.connection.id === id &&
        request === this.pendingRequest
      )
        this.pending = rows;
    } catch (error) {
      if (
        this.isConnected &&
        this.connection.id === id &&
        request === this.pendingRequest
      )
        this.error = this.errorText(error);
    }
  }

  private async loadRoles(id: string) {
    this.roles = [];
    try {
      if ((await getFeatures()).features?.rbac) {
        const { roles } = await getRoles();
        if (this.connection.id === id) this.roles = orderedRoles(roles);
      }
    } catch (error) {
      if (this.connection.id === id) this.error = this.errorText(error);
    }
  }

  private errorText(error: unknown) {
    return error instanceof Error
      ? error.message
      : 'Unable to update seat invitations.';
  }

  private async change(task: (id: string) => Promise<string>) {
    const id = this.connection.id;
    this.busy = true;
    this.error = '';
    this.message = '';
    try {
      const message = await task(id);
      if (this.connection.id === id) this.message = message;
    } catch (error) {
      if (this.connection.id === id) this.error = this.errorText(error);
    } finally {
      if (this.connection.id === id) this.busy = false;
    }
  }

  private save(change: ClaudeOrgConnectionUpdate) {
    return this.change(async (id) => {
      const connection = await claudeOrgApi.update(id, change);
      if (!this.isConnected || id !== this.connection.id) return '';
      this.dispatchEvent(
        new CustomEvent('connection-updated', { detail: connection })
      );
      return 'Invitation settings saved.';
    });
  }

  private invite(email: string) {
    return this.change(async (id) => {
      const delivery = await claudeOrgApi.inviteSeat(id, email);
      await this.loadPending(id);
      return delivery.email_sent
        ? 'Invitation sent.'
        : delivery.email_error || 'Invitation created. Email delivery failed.';
    });
  }

  private revoke(invitationId: string) {
    return this.change(async (id) => {
      await cancelInvitation(invitationId);
      await this.loadPending(id);
      return 'Invitation revoked.';
    });
  }

  private lastSeen(value: string) {
    return html`<time datetime=${value} title=${formatLocalDateTime(value)}
      >${relativeTime(value)}</time
    >`;
  }

  private memberCell(seat: ClaudeOrgSeat) {
    if (seat.linked_user_id)
      return html`<a
        href=${consoleHref(`/console/settings/users/${seat.linked_user_id}`)}
        >Member</a
      >`;
    if (this.pending.some((row) => row.email === seat.email))
      return html`Invitation pending`;
    const reason = !this.connection.enabled
      ? 'Enable this connection to invite seats.'
      : seat.identity_state === 'claimed' && !this.connection.invite_claimed
        ? 'This email is unverified. Verify the seat or turn on “Invite claimed seats too” above.'
        : '';
    return html`Not in Preloop
    ${
      seat.email
        ? html`<sl-button
              size="small"
              variant="text"
              ?disabled=${this.busy || !!reason}
              @click=${() => this.invite(seat.email!)}
              >Invite</sl-button
            >
            ${reason ? html`<div class="meta">${reason}</div>` : nothing}`
        : nothing
    }`;
  }

  render() {
    const c = this.connection;
    if (!c) return nothing;
    return html`<h3>Seat invitations</h3>
      <sl-switch
        .checked=${live(!!c.auto_invite)}
        ?disabled=${this.busy}
        @sl-change=${(event: Event) => this.save({ auto_invite: (event.target as HTMLInputElement).checked })}
      >
        Automatically invite Claude Team members who are not in Preloop
        yet</sl-switch
      >
      <p class="meta">
        For a single invitation, leave automatic invitations off and click
        Invite next to the seat. “Invite claimed seats too” applies to both
        manual and automatic invitations. Only invite device-reported addresses
        you recognize. Invitations use your account’s verified email domains. If
        you have none, choose which domains can receive invitations below.
      </p>
      <div class="options">
        <sl-switch
          .checked=${live(!!c.invite_claimed)}
          ?disabled=${this.busy}
          @sl-change=${(event: Event) => this.save({ invite_claimed: (event.target as HTMLInputElement).checked })}
          >Invite claimed seats too</sl-switch
        >
        <sl-select
          label="Invitation role"
          size="small"
          .value=${live(c.seat_invitation_role_id || 'default')}
          ?disabled=${this.busy}
          @sl-change=${(event: Event) => {
            const value = (event.target as HTMLSelectElement).value;
            void this.save({
              seat_invitation_role_id: value === 'default' ? null : value,
            });
          }}
        >
          <sl-option value="default">Account default</sl-option>
          ${this.roles.map((role) => html`<sl-option value=${role.id}>${roleTitle(role)}</sl-option>`)}
        </sl-select>
        <sl-input
          size="small"
          label="Fallback invitation domains"
          placeholder="example.com"
          .value=${live((c.seat_invitation_domains ?? c.allowed_email_domains).join(', '))}
          ?disabled=${this.busy}
          @sl-change=${(event: Event) => this.save({ seat_invitation_domains: parseDomains((event.target as HTMLInputElement).value) })}
        ></sl-input>
      </div>
      ${roleGuide(this.roles)}
      ${this.error || this.loadError ? html`<p role="alert">${this.error || this.loadError}</p>` : nothing}
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${
        this.loadError
          ? nothing
          : this.pager
            ? settingsRows(
                this.pager,
                'observed seats',
                'Seats appear after a plugin claim or a routed request.',
                (seat) =>
                  html` <div class="entry" tabindex="-1" data-row-focus>
                    <strong>${seat.email ?? 'Email not reported'}</strong>
                    <span>${this.memberCell(seat)}</span>
                    <small
                      >${seat.identity_state === 'claimed' ? 'Claimed' : 'Verified'}
                      ${seat.identity_state === 'verified' && seat.has_claimed_devices ? ' · Claimed devices' : nothing}
                      · First seen ${this.lastSeen(seat.first_seen_at)} · Last
                      seen ${this.lastSeen(seat.last_seen_at)}</small
                    >
                  </div>`
              )
            : this.seats === null
              ? html`<p role="status">Loading seats…</p>`
              : this.seats.length === 0
                ? html`<p class="meta" data-testid="no-seats">
                    Seats appear after a plugin claim or a routed request.
                  </p>`
                : html`<div class="table-wrap">
                    <table class="styled-table" data-testid="seats">
                      <thead>
                        <tr>
                          <th scope="col">Seat</th>
                          <th scope="col">Preloop member</th>
                          <th scope="col">Identity</th>
                          <th scope="col">First seen</th>
                          <th scope="col">Last seen</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${this.seats.map(
                          (seat) =>
                            html`<tr>
                              <td>${seat.email ?? 'Email not reported'}</td>
                              <td>${this.memberCell(seat)}</td>
                              <td>
                                ${
                                  seat.identity_state === 'claimed'
                                    ? html`<sl-badge variant="warning"
                                        >Claimed</sl-badge
                                      >`
                                    : html`<sl-badge variant="neutral"
                                        >Verified</sl-badge
                                      >`
                                }
                                ${seat.identity_state === 'verified' && seat.has_claimed_devices ? html` <sl-badge variant="warning">Claimed devices</sl-badge>` : nothing}
                              </td>
                              <td>${this.lastSeen(seat.first_seen_at)}</td>
                              <td>${this.lastSeen(seat.last_seen_at)}</td>
                            </tr>`
                        )}
                      </tbody>
                    </table>
                  </div>`
      }
      ${
        this.pending.length
          ? html`<h3>Pending seat invitations</h3>
              <ul>
                ${this.pending.map(
                  (row) =>
                    html`<li>
                      ${row.email}
                      <sl-button
                        size="small"
                        ?disabled=${this.busy}
                        @click=${() => this.revoke(row.id)}
                        >Revoke</sl-button
                      >
                    </li>`
                )}
              </ul>`
          : nothing
      }`;
  }

  static styles = [
    roleStyles,
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      h3 {
        font-size: var(--console-text-card-title);
        margin: 1.25rem 0 0.75rem;
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-600);
      }
      .options,
      li {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 1rem;
      }
      .options {
        margin-bottom: 1rem;
      }
      .table-wrap {
        overflow-x: auto;
      }
      sl-select {
        min-width: 12rem;
      }
      ul {
        padding: 0;
      }
      li {
        margin: 0.5rem 0;
      }
    `,
  ];
}
