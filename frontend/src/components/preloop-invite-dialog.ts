import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getTeams, getRoles, getFeatures, createInvitation } from '../api';
import type { Team, Role } from '../types';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import { roleLabel } from '../utils/role-label';

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/**
 * Permission names of a role. ``GET /roles`` returns permission objects
 * (``{id, name, description}``); plain names are accepted as well.
 */
export function permissionNames(role: Role): string[] {
  return (role.permissions || [])
    .map((entry) => (typeof entry === 'string' ? entry : entry?.name))
    .filter((name): name is string => Boolean(name));
}

/** One address the last send could not invite, and why. */
interface FailedInvite {
  email: string;
  reason: string;
}

@customElement('preloop-invite-dialog')
export class PreloopInviteDialog extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
      }

      .form-grid {
        display: grid;
        gap: 1.25rem;
        margin-top: 0.5rem;
      }

      .error-alert {
        margin-top: 1rem;
      }

      .success-alert,
      .unsent-alert {
        margin-top: 1rem;
      }

      .failure-list {
        margin: var(--sl-spacing-x-small) 0 0;
        padding-left: var(--sl-spacing-large);
      }

      sl-select::part(combobox) {
        max-height: 120px;
        overflow-y: auto;
      }
    `,
  ];

  @property({ type: Boolean })
  open = false;

  @state()
  private advancedRolesEnabled = false;

  @state()
  private emailsText = '';

  @state()
  private selectedRoleIds: string[] = [];

  @state()
  private selectedTeamIds: string[] = [];

  @state()
  private teams: Team[] = [];

  @state()
  private roles: Role[] = [];

  @state()
  private isLoading = false;

  @state()
  private isSending = false;

  @state()
  private error: string | null = null;

  @state()
  private successMessage: string | null = null;

  /** Addresses the last send could not invite, kept for a retry. */
  @state()
  private failedInvites: FailedInvite[] = [];

  /** Invitations that were created but whose email did not go out. */
  @state()
  private unsentInvites: FailedInvite[] = [];

  /** Whether the teams and roles have been asked for. */
  private dataRequested = false;

  /**
   * The teams and roles are read when the dialog first opens, not when the
   * page that hosts it mounts: the Overview and the invitations page each
   * carry a closed dialog, and both used to spend two requests on lists
   * nobody looked at (one of them a second copy of the page's own teams).
   */
  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open') && !this.open) {
      // A host may close the dialog by setting open=false directly; start the
      // next opening without the previous run's messages.
      this.error = null;
      this.successMessage = null;
      this.failedInvites = [];
      this.unsentInvites = [];
    }
    if (changed.has('open') && this.open && !this.dataRequested) {
      this.dataRequested = true;
      void this.loadData();
    }
  }

  async loadData() {
    this.isLoading = true;
    try {
      const features = await getFeatures();
      this.advancedRolesEnabled = features.features?.rbac === true;
      const [teamsRes, rolesRes] = await Promise.all([
        getTeams(0, 100).catch(() => ({ teams: [] })),
        this.advancedRolesEnabled
          ? getRoles().catch(() => ({ roles: [] }))
          : Promise.resolve({ roles: [] }),
      ]);
      this.teams = teamsRes.teams || [];
      this.roles = rolesRes.roles || [];
    } catch (e) {
      console.error('Failed to load data for invitation dialog:', e);
    } finally {
      this.isLoading = false;
    }
  }

  /**
   * What the selected roles leave the invited people unable to do with
   * agents, or null when nothing worth a warning is missing.
   *
   * Onboarding an agent needs ``manage_agents`` (every agent in the account)
   * or ``manage_own_agents`` (the agents the person owns, as the Developer
   * role grants). Flow permissions play no part in it.
   */
  get agentAccessWarning(): string | null {
    if (!this.advancedRolesEnabled || this.selectedRoleIds.length === 0)
      return null;
    const granted = new Set(
      this.roles
        .filter((r) => this.selectedRoleIds.includes(r.id))
        .flatMap((r) => permissionNames(r))
    );
    if (granted.has('manage_agents') || granted.has('manage_own_agents'))
      return null;
    const developer = this.roles.find((r) => r.name === 'developer');
    const hint = developer
      ? ` Add the ${roleLabel(developer.name)} role to let them onboard and manage their own agents.`
      : '';
    return `With these roles, the people you invite can't onboard agents or add their own.${hint}`;
  }

  /** Kept for callers that only need to know whether to warn. */
  get showPermissionWarning(): boolean {
    return this.agentAccessWarning !== null;
  }

  /**
   * Split the textarea into addresses. Anything that does not look like an
   * email is returned as invalid rather than dropped, so "jane@example.com,
   * bob" is reported instead of quietly inviting one person.
   */
  private parseEmails(): { valid: string[]; invalid: string[] } {
    const valid: string[] = [];
    const invalid: string[] = [];
    const seen = new Set<string>();
    for (const raw of (this.emailsText || '').split(/[\s,;]+/)) {
      const entry = raw.trim();
      if (!entry) continue;
      const key = entry.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      (EMAIL_PATTERN.test(entry) ? valid : invalid).push(entry);
    }
    return { valid, invalid };
  }

  async handleSendInvitations() {
    this.error = null;
    this.successMessage = null;
    this.failedInvites = [];
    this.unsentInvites = [];

    const { valid: emails, invalid } = this.parseEmails();
    if (invalid.length > 0) {
      this.error = `${invalid.length === 1 ? 'This is' : 'These are'} not ${invalid.length === 1 ? 'an email address' : 'email addresses'}: ${invalid.join(', ')}. Fix or remove ${invalid.length === 1 ? 'it' : 'them'}, then send again.`;
      return;
    }
    if (emails.length === 0) {
      this.error = 'Enter at least one email address.';
      return;
    }

    if (this.advancedRolesEnabled && this.selectedRoleIds.length === 0) {
      this.error = 'Choose at least one role for the people you invite.';
      return;
    }

    this.isSending = true;
    try {
      const results = await Promise.allSettled(
        emails.map((email) =>
          createInvitation({
            email,
            role_ids: this.advancedRolesEnabled
              ? this.selectedRoleIds
              : undefined,
            team_ids:
              this.selectedTeamIds.length > 0
                ? this.selectedTeamIds
                : undefined,
          })
        )
      );
      const failed: FailedInvite[] = [];
      const unsent: FailedInvite[] = [];
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') {
          if (result.value.email_sent === false) {
            unsent.push({
              email: emails[index],
              reason: result.value.email_error || 'The email was not sent.',
            });
          }
        } else {
          failed.push({
            email: emails[index],
            reason:
              result.reason instanceof Error && result.reason.message
                ? result.reason.message
                : 'Failed to send',
          });
        }
      });
      const sent = emails.length - failed.length;
      this.unsentInvites = unsent;

      if (sent > 0) {
        this.dispatchEvent(
          new CustomEvent('invitations-sent', {
            bubbles: true,
            composed: true,
            // partial keeps the host's dialog open: failed addresses stay to
            // retry, and unsent emails need a warning the admin can read.
            detail: { partial: failed.length > 0 || unsent.length > 0 },
          })
        );
      }

      if (failed.length > 0) {
        // Keep only the failed addresses, so a retry does not invite the
        // others twice.
        this.emailsText = failed.map((entry) => entry.email).join('\n');
        this.failedInvites = failed;
        this.error =
          sent > 0
            ? `Sent ${sent} · ${failed.length} failed. The failed ${failed.length === 1 ? 'address is' : 'addresses are'} left above to retry.`
            : `No invitations were sent.`;
        return;
      }

      this.emailsText = '';
      this.selectedRoleIds = [];
      this.selectedTeamIds = [];
      if (unsent.length > 0) {
        // Stay open: the admin has to tell these people another way.
        return;
      }
      this.successMessage = `Sent ${sent} invitation${sent === 1 ? '' : 's'}.`;

      // Auto close after a short delay so user sees the success state
      setTimeout(() => {
        this.open = false;
        this.successMessage = null;
        this.dispatchEvent(
          new CustomEvent('close', { bubbles: true, composed: true })
        );
      }, 1500);
    } catch (e) {
      this.error =
        e instanceof Error ? e.message : 'Failed to send invitations.';
    } finally {
      this.isSending = false;
    }
  }

  private handleClose() {
    this.open = false;
    this.error = null;
    this.successMessage = null;
    this.failedInvites = [];
    this.unsentInvites = [];
    this.dispatchEvent(
      new CustomEvent('close', { bubbles: true, composed: true })
    );
  }

  render() {
    return html`
      <sl-dialog
        label="Invite team members"
        ?open=${this.open}
        @sl-request-close=${this.handleClose}
        style="--width: 32rem;"
      >
        <div class="form-grid">
          <sl-textarea
            label="Email addresses"
            placeholder="jane@example.com, john@example.com"
            help-text="Separate addresses with commas, spaces or new lines."
            rows="3"
            .value=${this.emailsText}
            @sl-input=${(e: any) => {
              this.emailsText = e.target.value;
            }}
            ?disabled=${this.isSending}
          ></sl-textarea>

          ${
            this.advancedRolesEnabled
              ? html`<sl-select
                  label="Roles"
                  placeholder="Select roles for the invited users"
                  multiple
                  clearable
                  .value=${this.selectedRoleIds}
                  @sl-change=${(e: any) => {
                    this.selectedRoleIds = e.target.value;
                  }}
                  ?disabled=${this.isSending || this.isLoading}
                >
                  ${this.roles.map(
                    (role) => html`
                      <sl-option
                        .value=${role.id}
                        title=${role.description || ''}
                      >
                        ${roleLabel(role.name)}
                      </sl-option>
                    `
                  )}
                </sl-select>`
              : html`
                  <div>
                    <p>
                      Role permissions are available in Preloop Cloud and
                      Enterprise.
                    </p>
                    <sl-button
                      data-testid="upgrade-invitation-roles"
                      @click=${() =>
                        window.dispatchEvent(
                          new CustomEvent('show-upgrade-modal', {
                            detail: {
                              code: 'upgrade_required',
                              feature: 'rbac',
                            },
                          })
                        )}
                      >Explore role permissions</sl-button
                    >
                  </div>
                `
          }
          ${
            this.showPermissionWarning
              ? html`
                  <sl-alert
                    variant="neutral"
                    open
                    class="warning-alert"
                    data-testid="invite-agent-access-warning"
                  >
                    <sl-icon slot="icon" name="info-circle"></sl-icon>
                    ${this.agentAccessWarning}
                  </sl-alert>
                `
              : ''
          }

          <sl-select
            label="Teams (optional)"
            placeholder="Select teams for the invited users"
            multiple
            clearable
            .value=${this.selectedTeamIds}
            @sl-change=${(e: any) => {
              this.selectedTeamIds = e.target.value;
            }}
            ?disabled=${
              this.isSending || this.isLoading || this.teams.length === 0
            }
          >
            ${this.teams.map(
              (team) => html`
                <sl-option .value=${team.id}>${team.name}</sl-option>
              `
            )}
          </sl-select>

          ${
            this.error
              ? html`
                  <sl-alert
                    variant="danger"
                    open
                    class="error-alert"
                    role="alert"
                  >
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    ${this.error}
                    ${
                      this.failedInvites.length > 0
                        ? html`<ul class="failure-list">
                            ${this.failedInvites.map(
                              (entry) =>
                                html`<li>${entry.email}: ${entry.reason}</li>`
                            )}
                          </ul>`
                        : ''
                    }
                  </sl-alert>
                `
              : ''
          }
          ${
            this.unsentInvites.length > 0
              ? html`
                  <sl-alert
                    variant="warning"
                    open
                    class="unsent-alert"
                    role="status"
                  >
                    <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                    ${this.unsentInvites.length === 1 ? 'The invitation was' : 'These invitations were'}
                    created, but the email was not sent. Ask an administrator to
                    check the mail settings, then use Resend invitation on the
                    pending invitation.
                    <ul class="failure-list">
                      ${this.unsentInvites.map(
                        (entry) =>
                          html`<li>${entry.email}: ${entry.reason}</li>`
                      )}
                    </ul>
                  </sl-alert>
                `
              : ''
          }
          ${
            this.successMessage
              ? html`
                  <sl-alert
                    variant="success"
                    open
                    class="success-alert"
                    role="status"
                  >
                    <sl-icon slot="icon" name="check-circle"></sl-icon>
                    ${this.successMessage}
                  </sl-alert>
                `
              : ''
          }
        </div>

        <sl-button
          slot="footer"
          variant="primary"
          @click=${this.handleSendInvitations}
          ?loading=${this.isSending}
          ?disabled=${this.isLoading}
        >
          Send invitations
        </sl-button>
        <sl-button
          slot="footer"
          variant="default"
          @click=${this.handleClose}
          ?disabled=${this.isSending}
        >
          Cancel
        </sl-button>
      </sl-dialog>
    `;
  }
}
