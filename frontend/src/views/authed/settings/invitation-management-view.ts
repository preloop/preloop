import { memberName } from '../../../utils/member-name';
import {
  isNewConsole,
  subscribeConsolePreferences,
} from '../../../utils/console-preferences';
import '../members-view';
import { keyed } from 'lit/directives/keyed.js';
import {
  focusFormTitle,
  type FormRequest,
} from '../../../services/console-form';
import { consoleHref } from '../../../console-route-aliases';
import { relativeTime } from '../../../utils/relative-time';
import {
  formatFutureRelativeTime,
  formatAbsoluteTime,
  parseUTCDate,
} from '../../../utils/date';
import { ConsoleStatus } from '../../../controllers/console-status';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { InvitationAccess } from '../../../controllers/invitation-access';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import {
  getInvitations,
  resendInvitation,
  cancelInvitation,
  type FeaturesResponse,
} from '../../../api';
import type { Role, User, UserInvitation } from '../../../types';
import { roleTitle } from '../../../utils/role-label';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '../../../components/preloop-invite-dialog';
import '../../../components/view-header.ts';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import consoleStyles from '../../../styles/console-styles.css?inline';

@customElement('invitation-management-view')
export class InvitationManagementView extends LitElement {
  /** The Users page supplies its directory and shows only pending invitations. */
  @property({ attribute: false }) directory?: { users: User[]; roles: Role[] };

  private readonly accessibilityStatus = new ConsoleStatus(this);
  private readonly editPermissions = new InvitationAccess(
    this,
    'invitations',
    (keepEditor) => {
      ++this.requestId;
      this.invitations = [];
      if (!keepEditor) {
        this.initialEmail = '';
        this.isCreateModalOpen = false;
      }
      this.isLoading = true;
      this.error = null;
    },
    (features) => this.loadDirectory(features)
  );
  @state()
  private invitations: UserInvitation[] = [];

  @state()
  private isLoading = true;

  @state()
  private error: string | null = null;

  @state()
  private isCreateModalOpen = false;

  @state()
  private activeTab: 'pending' | 'accepted' | 'all' = 'pending';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      /* No page padding here: the shell pays the side inset
         (styles/console-styles.css, "The page box"). */
      :host {
        display: block;
      }

      /* The console table pattern (DESIGN.md "Tables and views"). */
      .invitations-table td {
        vertical-align: middle;
      }

      .invitation-email {
        font-weight: 600;
      }

      .date-cell {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        white-space: nowrap;
      }

      .actions-cell {
        width: 1%;
        white-space: nowrap;
      }

      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
        white-space: nowrap;
      }

      .form-grid {
        display: grid;
        gap: 1rem;
      }

      .error {
        color: var(--sl-color-danger-600);
        background: var(--sl-color-danger-50);
        padding: 1rem;
        border-radius: 4px;
        margin-bottom: 1rem;
      }

      .loading {
        display: flex;
        justify-content: center;
        align-items: center;
        padding: 4rem;
      }

      sl-tab-group {
        margin-bottom: 2rem;
      }
    `,
  ];

  /** Statuses are stored lower case; the chip says "Pending". */
  static statusLabel(status: string | null | undefined): string {
    const value = String(status || '').trim();
    if (!value) return 'Unknown';
    return value
      .replace(/_/g, ' ')
      .replace(/^\w/, (character) => character.toUpperCase());
  }

  @state()
  private featureEnabled = true;

  private requestId = 0;

  @state() private initialEmail = '';

  async openConsoleForm(request: FormRequest): Promise<void> {
    const { id, email, signal } = request;
    if (this.combinedDirectory) {
      await this.updateComplete;
      if (this.isConnected && !signal.aborted)
        await this.renderRoot
          .querySelector('members-view')
          ?.openConsoleForm(request);
      return;
    }
    if (
      id !== 'person.invite' ||
      signal.aborted ||
      !this.editPermissions.current(this.editPermissions.generation) ||
      !this.editPermissions.allows('invite_users')
    )
      return;
    this.initialEmail = email ?? '';
    this.isCreateModalOpen = true;
    signal.addEventListener(
      'abort',
      () => {
        this.initialEmail = '';
        this.isCreateModalOpen = false;
      },
      { once: true }
    );
    await focusFormTitle(this, signal, 'preloop-invite-dialog');
  }

  private tabFromUrl(): 'pending' | 'accepted' | 'all' {
    if (this.directory) return 'pending';
    const tab = new URLSearchParams(window.location.search).get('tab');
    return tab === 'accepted' || tab === 'all' ? tab : 'pending';
  }

  private get combinedDirectory(): boolean {
    const params = new URLSearchParams(location.search);
    return (
      !this.directory &&
      isNewConsole() &&
      params.get('classic') !== '1' &&
      !params.has('tab')
    );
  }

  private directoryLocation = '';

  private unbindFrame?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    this.directoryLocation = '';
    this.onAfterEnter();
    // See user-management-view: Classic has its own list to read.
    let combined = this.combinedDirectory;
    this.unbindFrame = subscribeConsolePreferences(() => {
      const before = combined;
      combined = this.combinedDirectory;
      if (before && !combined) this.editPermissions.reload();
    });
  }

  disconnectedCallback(): void {
    this.unbindFrame?.();
    super.disconnectedCallback();
  }

  /** Back and same-page actions reuse this route host. */
  onAfterEnter(): void {
    const next = location.pathname + location.search;
    if (this.directoryLocation === next) return;
    const previous = this.directoryLocation;
    const changed = !!this.directoryLocation;
    this.directoryLocation = next;
    this.requestUpdate();
    if (previous && !isNewConsole()) {
      const tab = this.tabFromUrl();
      if (this.activeTab !== tab) {
        this.activeTab = tab;
        if (this.featureEnabled && this.requestId) void this.fetchInvitations();
      }
      return;
    }
    if (changed) this.editPermissions.reload();
  }

  private loadDirectory(features?: FeaturesResponse): void {
    if (this.combinedDirectory) return;
    this.activeTab = this.tabFromUrl();
    this.featureEnabled =
      !features ||
      !!features.features?.user_management ||
      (isNewConsole() && !!features.features?.team_management);
    this.isLoading = false;
    if (!this.editPermissions.loaded) {
      this.error = 'Could not verify access to invitations.';
    } else if (
      this.featureEnabled &&
      this.editPermissions.allows('view_users')
    ) {
      void this.fetchInvitations();
    }

    if (
      !this.directory &&
      isNewConsole() &&
      this.featureEnabled &&
      new URLSearchParams(location.search).get('dialog') === 'invite' &&
      this.editPermissions.allows('invite_users')
    )
      this.isCreateModalOpen = true;
  }

  private canAct(generation: number, row: UserInvitation): boolean {
    return (
      this.editPermissions.current(generation) &&
      this.featureEnabled &&
      !this.isLoading &&
      this.editPermissions.inAccount(row) &&
      row.status === 'pending' &&
      this.visibleInvitations.includes(row) &&
      this.editPermissions.allows('view_users') &&
      this.editPermissions.allows('invite_users')
    );
  }

  async fetchInvitations(): Promise<void> {
    const generation = this.editPermissions.generation;
    if (
      !this.featureEnabled ||
      !this.editPermissions.current(generation) ||
      !this.editPermissions.allows('view_users')
    )
      return;
    const requestId = ++this.requestId;
    const current = (): boolean =>
      requestId === this.requestId && this.editPermissions.current(generation);
    this.invitations = [];
    this.isLoading = true;
    this.error = null;
    try {
      const status = this.activeTab === 'all' ? undefined : this.activeTab;
      const rows: UserInvitation[] = [];
      do {
        const page = await getInvitations(rows.length, 100, status, current);
        if (!current()) return;
        if (
          !Array.isArray(page.invitations) ||
          page.invitations.some((row) => !this.editPermissions.inAccount(row))
        )
          throw new Error('Could not verify the invitation list.');
        rows.push(...page.invitations);
        if (!page.invitations.length || rows.length >= (page.total ?? 0)) break;
      } while (this.directory);
      this.invitations = rows;
    } catch (error) {
      if (!current()) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to fetch invitations';
    } finally {
      if (current()) this.isLoading = false;
    }
  }

  async handleResendInvitation(invitation: UserInvitation): Promise<void> {
    const generation = this.editPermissions.generation;
    const current = (): boolean => this.canAct(generation, invitation);
    if (!current()) return;
    try {
      if (
        !(await this.editPermissions.mayChangeInvitation(generation)) ||
        !current()
      )
        return;
      const delivery = await resendInvitation(invitation.id, current);
      if (!current()) return;
      if (delivery.email_sent) {
        showToast(`Invitation resent to ${invitation.email}.`, 'success');
      } else {
        showToast(
          `The invitation to ${invitation.email} is still valid, but the email was not sent. ${delivery.email_error ?? ''}`,
          'warning'
        );
      }
    } catch (error) {
      if (!current()) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to resend invitation';
    }
  }

  async handleCancelInvitation(invitation: UserInvitation): Promise<void> {
    const generation = this.editPermissions.generation;
    const current = (): boolean => this.canAct(generation, invitation);
    if (!current()) return;
    const action = this.directory ? 'Revoke' : 'Cancel';
    const confirmed = await confirmDialog({
      title: `${action} invitation?`,
      message: `${action} the invitation to ${invitation.email}?`,
      detail:
        'The link in their email stops working. You can send a new invitation later.',
      confirmLabel: `${action} invitation`,
      cancelLabel: 'Keep invitation',
      variant: 'danger',
    });
    if (!confirmed || !current()) {
      return;
    }

    try {
      if (
        !(await this.editPermissions.mayChangeInvitation(generation)) ||
        !current()
      )
        return;
      await cancelInvitation(invitation.id, current);
      if (!current()) return;
      await this.fetchInvitations();
    } catch (error) {
      if (!current()) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to cancel invitation';
    }
  }

  getStatusVariant(
    status: string
  ): 'success' | 'warning' | 'neutral' | 'danger' {
    switch (status) {
      case 'accepted':
        return 'success';
      case 'pending':
        return 'warning';
      case 'expired':
        return 'danger';
      case 'cancelled':
        return 'neutral';
      default:
        return 'neutral';
    }
  }

  render() {
    // The new console folds members and invitations into one People list.
    if (this.combinedDirectory)
      return keyed(this.directoryLocation, html`<members-view></members-view>`);
    if (this.directory) {
      if (this.isLoading || !this.featureEnabled) return nothing;
      return html`
        ${this.error ? html`<div class="error" role="alert">${this.error}</div>` : nothing}
        ${
          this.visibleInvitations.length
            ? html`<h3>Pending invitations</h3>
                ${this.renderInvitations()}`
            : nothing
        }
      `;
    }
    if (!this.featureEnabled) {
      return html`
        <div class="loading">
          <p>Invitation management is not available in this edition.</p>
        </div>
      `;
    }

    const canInvite = this.editPermissions.allows('invite_users');
    return html`
      <view-header headerText="Invitations" width="narrow">
        <div slot="main-column">
          <sl-tooltip content=${!canInvite ? 'Requires invite_users' : ''}
            ><sl-button
              ?disabled=${!canInvite}
              variant="primary"
              @click=${() => (this.isCreateModalOpen = canInvite)}
            >
              <sl-icon slot="prefix" name="envelope-plus"></sl-icon>
              Invite people
            </sl-button></sl-tooltip
          >
        </div>
      </view-header>

      ${
        this.error
          ? html`<div class="error" role="alert">${this.error}</div>`
          : ''
      }
      ${this.renderList()}
      ${
        canInvite || this.editPermissions.keepEditor
          ? html`<preloop-invite-dialog
              resume="invitations"
              .initialEmail=${this.initialEmail}
              ?open=${this.isCreateModalOpen}
              @close=${() => {
                this.initialEmail = '';
                this.isCreateModalOpen = false;
              }}
              @invitations-sent=${(e: CustomEvent) => {
                if (!e.detail?.partial) {
                  this.initialEmail = '';
                  this.isCreateModalOpen = false;
                }
                void this.fetchInvitations();
              }}
            ></preloop-invite-dialog>`
          : nothing
      }
    `;
  }

  private renderList() {
    if (this.isLoading) {
      return html`
        <div class="loading">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
        </div>
      `;
    }

    if (!this.editPermissions.allows('view_users')) return nothing;
    return html`
      <sl-tab-group
        @sl-tab-show=${(e: CustomEvent) => {
          const tab = e.detail.name;
          if (tab !== 'pending' && tab !== 'accepted' && tab !== 'all') return;
          if (tab === this.activeTab) return;
          this.activeTab = tab;
          const url = new URL(window.location.href);
          if (tab === 'pending') url.searchParams.delete('tab');
          else url.searchParams.set('tab', tab);
          window.history.replaceState(window.history.state, '', url);
          void this.fetchInvitations();
        }}
      >
        <sl-tab
          slot="nav"
          panel="pending"
          ?active=${this.activeTab === 'pending'}
        >
          Pending
        </sl-tab>
        <sl-tab
          slot="nav"
          panel="accepted"
          ?active=${this.activeTab === 'accepted'}
          >Accepted</sl-tab
        >
        <sl-tab slot="nav" panel="all" ?active=${this.activeTab === 'all'}
          >All</sl-tab
        >

        <sl-tab-panel name="pending">
          ${this.renderInvitations()}
        </sl-tab-panel>
        <sl-tab-panel name="accepted">
          ${this.renderInvitations()}
        </sl-tab-panel>
        <sl-tab-panel name="all"> ${this.renderInvitations()} </sl-tab-panel>
      </sl-tab-group>
    `;
  }

  /**
   * The invitations the active tab is about. The list endpoint is asked for
   * the tab's status, but a server that ignores the filter returns all of
   * them, and the Pending tab must never call a cancelled one pending.
   */
  private get visibleInvitations(): UserInvitation[] {
    if (this.activeTab === 'all') return this.invitations;
    return this.invitations.filter(
      (invitation) =>
        String(invitation.status || '').toLowerCase() === this.activeTab
    );
  }

  renderInvitations() {
    const invitations = this.visibleInvitations;
    if (invitations.length === 0) {
      const empty =
        this.activeTab === 'all'
          ? 'No invitations yet.'
          : `No ${this.activeTab} invitations.`;
      return html`
        <div class="empty-state">
          <sl-icon
            name="envelope"
            style="font-size: 3rem; margin-bottom: 1rem;"
          ></sl-icon>
          <p>${empty}</p>
          ${
            this.activeTab === 'pending' && !this.error
              ? html`<a
                  href=${consoleHref('/console/settings/invitations?tab=accepted')}
                  >View accepted invitations</a
                >`
              : nothing
          }
        </div>
      `;
    }

    return html`
      <sl-card class="table-card">
        <div class="table-scroll">
          <table
            class="styled-table invitations-table"
            aria-label="Invitations"
          >
            <thead>
              <tr>
                <th scope="col">Email</th>
                ${
                  this.directory
                    ? html`<th scope="col">Role</th>
                        <th scope="col">Invited by</th>`
                    : nothing
                }
                <th scope="col">Status</th>
                <th scope="col">Sent</th>
                ${
                  this.directory
                    ? nothing
                    : html`
                        <th scope="col">Expires</th>
                        <th scope="col">Accepted</th>
                      `
                }
                <th scope="col"><span class="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              ${repeat(
                invitations,
                (invitation) => invitation.id,
                (invitation) => this.renderInvitationRow(invitation)
              )}
            </tbody>
          </table>
        </div>
      </sl-card>
    `;
  }

  /**
   * When a pending invitation stops working, as a countdown ("in 7d"). A
   * column of ages beside a bare date reads as two kinds of fact.
   */
  static expiresLabel(value: string, now: Date = new Date()): string {
    const remaining = parseUTCDate(value).getTime() - now.getTime();
    if (remaining <= 0) return 'Expired';
    if (remaining < 86400000) return formatFutureRelativeTime(value, now);
    return `in ${Math.ceil(remaining / 86400000)}d`;
  }

  /** A date cell: relative, with the absolute in the tooltip. */
  private renderDate(value: string | null | undefined, future = false) {
    if (!value) return nothing;
    if (!future) return relativeTime(value);
    const label = InvitationManagementView.expiresLabel(value);
    return html`<span title=${formatAbsoluteTime(value)}>${label}</span>`;
  }

  private renderDirectoryCells(
    invitation: UserInvitation
  ): ReturnType<typeof html> | typeof nothing {
    if (!this.directory) return nothing;
    const { users, roles } = this.directory;
    const inviter = users.find((user) => user.id === invitation.invited_by);
    const labels = invitation.role_ids?.split(',').map((id) => {
      const role = roles.find((role) => role.id === id.trim());
      return role ? roleTitle(role) : 'Unknown role';
    });
    return html`<td>${labels?.join(', ') || '—'}</td>
      <td>${memberName(inviter) || '—'}</td>`;
  }

  private renderInvitationRow(invitation: UserInvitation) {
    const pending = invitation.status === 'pending';
    const canInvite = this.editPermissions.allows('invite_users');
    return html`
      <tr data-invitation-id=${invitation.id}>
        <td class="invitation-email">${invitation.email}</td>
        ${this.renderDirectoryCells(invitation)}
        <td>
          <sl-badge
            class="status-chip"
            pill
            variant=${this.getStatusVariant(invitation.status)}
            >${InvitationManagementView.statusLabel(invitation.status)}</sl-badge
          >
        </td>
        <td class="date-cell">
          <time datetime=${invitation.created_at}
            >${this.directory ? formatAbsoluteTime(invitation.created_at) : this.renderDate(invitation.created_at)}</time
          >
        </td>
        ${
          this.directory
            ? nothing
            : html`
                <td class="date-cell">
                  ${pending ? this.renderDate(invitation.expires_at, true) : nothing}
                </td>
                <td class="date-cell">
                  ${this.renderDate(invitation.accepted_at)}
                </td>
              `
        }
        <td class="actions-cell">
          ${
            this.directory && pending
              ? html`<sl-button
                    size="small"
                    data-action="resend"
                    ?disabled=${!canInvite}
                    @click=${() => this.handleResendInvitation(invitation)}
                    >Resend</sl-button
                  >
                  <sl-button
                    size="small"
                    variant="danger"
                    outline
                    data-action="cancel"
                    ?disabled=${!canInvite}
                    @click=${() => this.handleCancelInvitation(invitation)}
                    >Revoke</sl-button
                  >`
              : pending
                ? html`<sl-dropdown
                    class="row-menu"
                    placement="bottom-end"
                    hoist
                  >
                    <sl-icon-button
                      slot="trigger"
                      name="three-dots-vertical"
                      label="Actions for ${invitation.email}"
                    ></sl-icon-button>
                    <sl-menu>
                      <sl-menu-item
                        data-action="resend"
                        ?disabled=${!canInvite}
                        title=${canInvite ? '' : 'Requires invite_users'}
                        @click=${() => this.handleResendInvitation(invitation)}
                      >
                        <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
                        Resend invitation
                      </sl-menu-item>
                      <sl-divider></sl-divider>
                      <sl-menu-item
                        class="danger-item"
                        data-action="cancel"
                        ?disabled=${!canInvite}
                        title=${canInvite ? '' : 'Requires invite_users'}
                        @click=${() => this.handleCancelInvitation(invitation)}
                      >
                        <sl-icon slot="prefix" name="x-lg"></sl-icon>
                        Cancel invitation
                      </sl-menu-item>
                    </sl-menu>
                  </sl-dropdown>`
                : invitation.status === 'accepted'
                  ? html`Joined
                    ${this.editPermissions.allows('view_users') ? html` · <a href="/console/settings/users">View members</a>` : nothing}`
                  : nothing
          }
        </td>
      </tr>
    `;
  }
}
