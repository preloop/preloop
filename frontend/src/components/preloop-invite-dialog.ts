import { invitationLimit } from '../services/plan-limit';
import { consoleHref } from '../console-route-aliases';
import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  ApiError,
  fetchWithAuth,
  getUserProfile,
  hasPermission,
  type UserProfile,
  getRoles,
  getFeatures,
  createInvitation,
} from '../api';
import { InvitationSession } from '../controllers/invitation-session';
import { REST_API_PREFIX } from '../api-path';
import { visibleHost } from '../controllers/invitation-access';
import {
  canInvite,
  startTeamTrial,
  takeInviteDraft,
  type InvitePage,
} from './invitation-checkout';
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
import { permissionNames, renderRoles, roleStyles } from './role-picker';
import { roleLabel } from '../utils/role-label';

export { permissionNames } from './role-picker';

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Only an ordinary Teams refusal can leave the picker unavailable. */
async function readTeamOptions(current: () => boolean): Promise<Team[] | null> {
  // getTeams discards the status, including sign-in and step-up challenges.
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams?skip=0&limit=100`,
    { isCurrent: current }
  );
  if (response.status === 403) {
    const body = await response.json().catch(() => null);
    const code = body?.detail?.code ?? body?.code;
    if (!code || code === 'permission_denied' || code === 'forbidden')
      return null;
  }
  if (!response.ok) throw new Error('Could not load teams.');
  const { teams } = await response.json();
  if (!Array.isArray(teams)) throw new Error('Could not verify teams.');
  return teams;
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
    roleStyles,
    css`
      :host {
        display: block;
      }

      .form-grid {
        display: grid;
        gap: 1.25rem;
        margin-top: 0.5rem;
      }

      .role-hint {
        font-size: var(--console-text-body, 14px);
        line-height: 1.5;
      }

      .team-status {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      .error-alert a {
        margin-inline-start: 0.3em;
        color: var(--sl-color-primary-600);
        text-decoration: underline;
      }
      .error-alert {
        display: block;
        overflow-wrap: anywhere;
      }

      .success-alert {
        margin-top: 1rem;
      }

      .failure-list {
        margin: var(--sl-spacing-x-small) 0;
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

  /** A suggestion for this opening only. The person chooses every role. */
  @property({ attribute: false }) initialEmail = '';

  @state()
  private advancedRolesEnabled = false;

  @state()
  private emailsText = '';

  @state()
  private selectedRoleIds: string[] = [];

  @state()
  private selectedTeamIds: string[] = [];

  @state()
  private teams: Team[] | null = [];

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

  @state() private teamRequired = false;
  @state() private planLimit = false;
  private closeTimer?: number;
  /** Whether the teams and roles have been asked for. */
  private dataRequested = false;
  @state() private loadFailed = false;

  /** Only the settings page named by the return may claim a checkout draft. */
  @property() resume?: InvitePage;
  @state() private reviewAccess = false;
  private generation = 0;
  // Closing retires the editor. Renewing only supersedes access reads and
  // request retries, so replies to an already dispatched batch can settle.
  private revision = 0;
  private validation?: Promise<void>;
  private owner?: UserProfile;
  private readonly renewal = new InvitationSession(
    this,
    () => (this.open ? this.owner : undefined),
    () => {
      this.resetAccess();
      if (this.open) this.handleClose();
    },
    () => {
      if (this.open && visibleHost(this)) void this.loadData();
      else if (this.dataRequested || this.owner) this.resetAccess();
    }
  );
  private created = new Set<string>();
  @state() private unconfirmed: string[] = [];

  disconnectedCallback(): void {
    this.resetAccess();
    this.open = false;
    super.disconnectedCallback();
  }

  private resetAccess(): void {
    ++this.generation;
    this.validation = undefined;
    window.clearTimeout(this.closeTimer);
    this.dataRequested = false;
    this.owner = undefined;
    this.advancedRolesEnabled = false;
    this.roles = [];
    this.teams = [];
    this.isSending = false;
    this.isLoading = false;
    this.loadFailed = false;
  }

  protected async firstUpdated(): Promise<void> {
    if (!this.resume || this.open) return;
    const generation = this.generation;
    const current = (): boolean =>
      generation === this.generation &&
      visibleHost(this) &&
      !this.open &&
      this.renewal.current;
    let owner: UserProfile | undefined;
    const draft = await takeInviteDraft(
      this.resume,
      current,
      false,
      (profile) => {
        owner = profile;
      }
    ).catch(() => null);
    if (!draft || !owner || !current()) return;
    this.owner = owner;
    this.emailsText = draft.emails;
    this.selectedRoleIds = draft.roleIds;
    this.selectedTeamIds = draft.teamIds;
    this.open = true;
  }

  private current(generation: number): boolean {
    return (
      generation === this.generation &&
      this.renewal.current &&
      this.open &&
      visibleHost(this)
    );
  }

  protected updated(changed: Map<string, unknown>): void {
    const alert = this.error ? '.error-alert' : '.unsent-alert';
    if (
      (changed.has('error') && this.error) ||
      (changed.has('unsentInvites') && this.unsentInvites.length)
    ) {
      // Wait until Shoelace has rendered the alert inside the scrolling body.
      requestAnimationFrame(() =>
        this.renderRoot.querySelector(alert)?.scrollIntoView({ block: 'start' })
      );
    }
  }

  private async checkout(): Promise<void> {
    const generation = this.generation;
    const revision = this.revision;
    const current = (): boolean =>
      revision === this.revision && this.current(generation);
    if (
      this.isSending ||
      this.isLoading ||
      this.loadFailed ||
      this.reviewAccess ||
      !this.teamRequired ||
      !this.owner ||
      !this.current(generation)
    )
      return;
    this.isSending = true;
    try {
      const message = await startTeamTrial(
        {
          emails: this.emailsText,
          roleIds: this.selectedRoleIds,
          teamIds: this.selectedTeamIds,
        },
        this.owner,
        current,
        this.renewal.verified,
        this.resume
      );
      if (!current()) return;
      if (message) {
        this.teamRequired = false;
        this.planLimit = false;
        this.error = message;
      }
    } catch (error) {
      if (!current()) return;
      this.error =
        error instanceof Error ? error.message : 'Could not open checkout.';
    } finally {
      if (generation === this.generation) this.isSending = false;
    }
  }

  /**
   * The teams and roles are read when the dialog first opens, not when the
   * page that hosts it mounts: the Overview and the invitations page each
   * carry a closed dialog, and both used to spend two requests on lists
   * nobody looked at (one of them a second copy of the page's own teams).
   */
  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open') && !this.open) {
      ++this.generation;
      this.reviewAccess = false;
      this.isSending = false;
      if (this.isLoading) this.resetAccess();
      window.clearTimeout(this.closeTimer);
      // A host may close the dialog by setting open=false directly; start the
      // next opening without the previous run's messages.
      this.selectedRoleIds = [];
      this.selectedTeamIds = [];
      this.emailsText = '';
      this.teamRequired = false;
      this.planLimit = false;
      this.error = null;
      this.successMessage = null;
      this.failedInvites = [];
      this.unsentInvites = [];
      this.unconfirmed = [];
      this.created.clear();
    }
    if (
      (changed.has('open') || changed.has('initialEmail')) &&
      this.open &&
      this.initialEmail
    )
      this.emailsText = this.initialEmail;
    if (changed.has('open') && this.open && !this.dataRequested) {
      void this.loadData();
    }
  }

  loadData(): Promise<void> {
    const generation = this.generation;
    const revision = ++this.revision;
    const current = (): boolean =>
      revision === this.revision && this.current(generation);
    this.isLoading = true;
    this.dataRequested = true;
    this.loadFailed = false;
    // The cache reset finishes after the invalidation listeners run.
    this.validation = Promise.resolve().then(async () => {
      try {
        if (current()) await this.readAccess(current);
      } catch {
        if (!current()) return;
        this.dataRequested = false;
        this.loadFailed = true;
      } finally {
        if (generation === this.generation && revision === this.revision) {
          this.isLoading = false;
          this.validation = undefined;
        }
      }
    });
    return this.validation;
  }

  private async readAccess(current: () => boolean): Promise<void> {
    const [features, profile] = await Promise.all([
      getFeatures().catch(() => undefined),
      getUserProfile().catch(() => undefined),
    ]);
    if (!current()) return;
    if (
      !profile ||
      !canInvite(profile, this.owner, this.resume) ||
      !features?.features ||
      features.features.user_management === false ||
      (this.advancedRolesEnabled && features.features.rbac !== true)
    ) {
      this.resetAccess();
      this.handleClose();
      return;
    }
    this.owner = profile;
    const advanced = features.features.rbac === true;
    const [teams, rolesRes] = await Promise.all([
      hasPermission(profile.permissions, 'view_teams')
        ? readTeamOptions(current)
        : [],
      advanced ? getRoles(current) : { roles: [] },
    ]);
    if (!current()) return;
    // Keep saved choices intact until the required options can be verified.
    if (
      teams === null &&
      (this.selectedTeamIds.length ||
        this.teamRequired ||
        this.planLimit ||
        typeof features.features.rbac !== 'boolean')
    )
      throw new Error('Could not verify access options.');
    if (
      !Array.isArray(rolesRes.roles) ||
      (advanced && !rolesRes.roles.length) ||
      rolesRes.roles.some(
        (role) =>
          !role.id?.trim() ||
          !role.name?.trim() ||
          ('account_id' in role &&
            role.account_id !== profile.account_id &&
            !(role.account_id === null && role.is_system_role === true))
      ) ||
      teams?.some(
        (team) =>
          !team.id?.trim() ||
          !team.name?.trim() ||
          (team.account_id !== undefined &&
            team.account_id !== profile.account_id)
      )
    )
      throw new Error('Could not verify access options.');

    const changed =
      this.selectedRoleIds.some((id) => {
        const before = this.roles.find((role) => role.id === id);
        const after = rolesRes.roles.find((role) => role.id === id);
        return (
          !after ||
          (before &&
            (before.name !== after.name ||
              JSON.stringify(permissionNames(before).sort()) !==
                JSON.stringify(permissionNames(after).sort())))
        );
      }) ||
      this.selectedTeamIds.some((id) => {
        const before = this.teams?.find((team) => team.id === id);
        const after = teams?.find((team) => team.id === id);
        return !after || (before && before.name !== after.name);
      });
    if (changed) {
      this.selectedRoleIds = [];
      this.selectedTeamIds = [];
      this.reviewAccess = true;
    }
    this.advancedRolesEnabled = advanced;
    this.teams = teams;
    this.roles = rolesRes.roles;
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
    return `With these roles alone, people can't onboard agents.${hint}`;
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

  async handleSendInvitations(): Promise<void> {
    const generation = this.generation;
    if (
      !this.current(generation) ||
      !this.owner ||
      this.reviewAccess ||
      this.isLoading ||
      this.loadFailed ||
      this.isSending
    )
      return;
    const { valid: emails, invalid } = this.parseEmails();
    if (
      emails.some(
        (email) =>
          this.created.has(email.toLowerCase()) ||
          this.unconfirmed.some(
            (previous) => previous.toLowerCase() === email.toLowerCase()
          )
      )
    ) {
      this.error =
        'Check existing invitations before trying this address again.';
      return;
    }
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

    const requested = this.revision;
    this.isSending = true;
    try {
      const profile = await getUserProfile();
      // The profile check itself can renew the token. No invitation has
      // been requested yet. Wait for the matching options before dispatch.
      while (this.current(generation) && this.validation) await this.validation;
      if (!this.current(generation) || this.loadFailed || this.reviewAccess)
        return;
      const verified = requested === this.revision ? profile : this.owner;
      if (
        !verified ||
        !canInvite(verified, this.owner, this.resume) ||
        (this.selectedTeamIds.length &&
          !hasPermission(verified.permissions, 'view_teams'))
      ) {
        this.resetAccess();
        this.handleClose();
        return;
      }
      if (this.advancedRolesEnabled && !this.selectedRoleIds.length) {
        this.reviewAccess = true;
        return;
      }
      const revision = this.revision;
      const current = (): boolean =>
        revision === this.revision && this.current(generation);
      const results = await Promise.allSettled(
        emails.map((email) =>
          createInvitation(
            {
              email,
              role_ids: this.advancedRolesEnabled
                ? this.selectedRoleIds
                : undefined,
              team_ids:
                this.selectedTeamIds.length > 0
                  ? this.selectedTeamIds
                  : undefined,
            },
            { passive: true, isCurrent: current }
          )
        )
      );
      // Never replay a batch. Keep its actual outcomes only if this same
      // editor survived every intervening membership check.
      while (this.current(generation) && this.validation) await this.validation;
      if (!this.current(generation)) return;
      this.error = null;
      this.teamRequired = false;
      this.planLimit = false;
      this.successMessage = null;
      const previousCreations = this.created.size;
      const failed: FailedInvite[] = [];
      const unsent: FailedInvite[] = [];
      results.forEach((result, index) => {
        const email = emails[index]!;
        if (result.status === 'fulfilled') {
          const row = result.value;
          if (
            !row?.id ||
            (row.status && row.status !== 'pending') ||
            (row.email && row.email.toLowerCase() !== email.toLowerCase())
          ) {
            this.unconfirmed = [...this.unconfirmed, email];
            return;
          }
          this.created.add(email.toLowerCase());
          if (row.email_sent === false) {
            unsent.push({
              email: emails[index],
              reason: result.value.email_error || 'The email was not sent.',
            });
          }
        } else {
          if (
            !(result.reason instanceof ApiError) ||
            result.reason.status >= 500
          ) {
            this.unconfirmed = [...this.unconfirmed, email];
            return;
          }
          const limit =
            result.reason.status === 402
              ? invitationLimit(
                  result.reason.detail,
                  hasPermission(
                    this.owner?.permissions ?? null,
                    'manage_billing'
                  )
                )
              : undefined;
          if (limit?.trial) this.teamRequired = true;
          else if (limit) this.planLimit = true;
          failed.push({
            email: emails[index],
            reason:
              limit?.message ??
              (result.reason instanceof Error && result.reason.message
                ? result.reason.message
                : 'Failed to send'),
          });
        }
      });
      this.failedInvites = failed;
      const created = this.created.size;
      this.unsentInvites = [...this.unsentInvites, ...unsent];
      const count = this.unsentInvites.length;
      const summary = count ? this.creationSummary : `Sent ${created}`;

      if (created > previousCreations) {
        this.dispatchEvent(
          new CustomEvent('invitations-sent', {
            bubbles: true,
            composed: true,
            // partial keeps the host's dialog open: failed addresses stay to
            // retry, and unsent emails need a warning the admin can read.
            detail: {
              partial:
                failed.length > 0 || count > 0 || this.unconfirmed.length > 0,
            },
          })
        );
      }

      if (failed.length > 0) {
        // Keep only the failed addresses, so a retry does not invite the
        // others twice.
        if (emails.length > failed.length)
          this.emailsText = failed.map((entry) => entry.email).join('\n');
        this.error =
          created > 0
            ? `${summary} · ${failed.length} failed. The failed ${failed.length === 1 ? 'address is' : 'addresses are'} left in the form to retry.`
            : this.unconfirmed.length
              ? 'Some invitations could not be confirmed.'
              : 'No invitations were sent.';
        return;
      }

      this.emailsText = '';
      this.selectedRoleIds = [];
      this.selectedTeamIds = [];
      if (count || this.unconfirmed.length) {
        if (!count && created) this.successMessage = summary;
        // Stay open: the admin has to tell these people another way.
        return;
      }
      this.successMessage = `Sent ${created} invitation${created === 1 ? '' : 's'}.`;

      // Auto close after a short delay so user sees the success state
      this.closeTimer = window.setTimeout(() => {
        this.open = false;
        this.successMessage = null;
        this.dispatchEvent(
          new CustomEvent('close', { bubbles: true, composed: true })
        );
      }, 1500);
    } catch (e) {
      if (!this.current(generation) || requested !== this.revision) return;
      this.error =
        e instanceof Error ? e.message : 'Failed to send invitations.';
    } finally {
      if (generation === this.generation) this.isSending = false;
    }
  }

  private get creationSummary(): string {
    const count = this.unsentInvites.length;
    return `Created ${this.created.size} (${count} ${count === 1 ? 'email' : 'emails'} not sent)`;
  }

  private handleClose(): void {
    this.open = false;
    this.error = null;
    this.successMessage = null;
    this.failedInvites = [];
    this.unsentInvites = [];
    this.dispatchEvent(
      new CustomEvent('close', { bubbles: true, composed: true })
    );
  }

  render(): ReturnType<typeof html> {
    const locked = this.isLoading || this.loadFailed || this.isSending;
    return html`
      <sl-dialog
        label="Invite people"
        ?open=${this.open}
        @sl-request-close=${(event: Event) => {
          if (this.isSending) event.preventDefault();
          else this.handleClose();
        }}
        style="--width: 38rem;"
      >
        <div class="form-grid">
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
                    ${this.planLimit ? html`<a href=${consoleHref('/console/settings/plan')}>Compare plans</a>` : ''}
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
                    ${
                      this.teamRequired
                        ? html`
                            <sl-button
                              variant="primary"
                              size="small"
                              ?disabled=${locked || this.reviewAccess}
                              ?loading=${this.isSending}
                              @click=${this.checkout}
                              >Start Team trial</sl-button
                            >
                          `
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
                    ${!this.failedInvites.length ? html`<strong>${this.creationSummary} · 0 failed</strong><br />` : ''}
                    ${
                      this.unsentInvites.length === 1
                        ? 'The invitation was created, but the email was not sent.'
                        : 'The invitations were created, but the emails were not sent.'
                    }
                    Ask an administrator to check the mail settings, then use
                    Resend invitation on the pending invitation.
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
            this.reviewAccess
              ? html`<sl-alert variant="warning" open role="alert">
                  Some saved access choices are unavailable. Review roles and
                  teams before sending.
                  <sl-button
                    size="small"
                    ?disabled=${locked}
                    @click=${() => {
                      if (!locked) this.reviewAccess = false;
                    }}
                    >Confirm access</sl-button
                  >
                </sl-alert>`
              : ''
          }
          <div class="role-hint">
            People can join with their existing account or create one.
          </div>
          <sl-textarea
            label="Email addresses"
            placeholder="Enter one or more email addresses"
            help-text="Separate addresses with commas, spaces or new lines."
            rows="2"
            .value=${this.emailsText}
            @sl-input=${(e: any) => {
              if (!locked) this.emailsText = e.target.value;
            }}
            ?disabled=${locked}
          ></sl-textarea>

          ${
            this.isLoading
              ? html`<span role="status">Loading access options…</span>`
              : this.loadFailed
                ? html`<div role="alert">
                    Could not load access options.
                    <sl-button size="small" @click=${this.loadData}
                      >Try again</sl-button
                    >
                  </div>`
                : this.advancedRolesEnabled
                  ? renderRoles(this.roles, {
                      ids: this.selectedRoleIds,
                      disabled: this.isSending,
                      toggle: (id, checked) => {
                        if (this.isLoading || this.isSending || !this.open)
                          return;
                        this.selectedRoleIds = checked
                          ? [...this.selectedRoleIds, id]
                          : this.selectedRoleIds.filter(
                              (value) => value !== id
                            );
                      },
                    })
                  : html`
                      <div>
                        <p>
                          Everyone in this account has full access. Choose roles
                          in Preloop Cloud or Preloop Enterprise.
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
            !this.isLoading && !this.loadFailed && this.showPermissionWarning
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
          ${
            this.teams === null && !this.isLoading && !this.loadFailed
              ? html`<div class="role-hint team-status">
                  <span role="status"
                    >Team options are unavailable. You can invite people without
                    a team.</span
                  >
                  <sl-button
                    size="small"
                    ?disabled=${locked}
                    @click=${this.loadData}
                    >Reload teams</sl-button
                  >
                </div>`
              : html`<sl-select
                  label="Teams (optional)"
                  placeholder="Select teams for the invited users"
                  multiple
                  clearable
                  .value=${this.selectedTeamIds}
                  @sl-change=${(e: any) => {
                    if (!locked) this.selectedTeamIds = e.target.value;
                  }}
                  ?disabled=${locked || !this.teams?.length}
                >
                  ${
                    this.isLoading || this.loadFailed
                      ? ''
                      : this.teams?.map(
                          (team) => html`
                            <sl-option .value=${team.id}
                              >${team.name}</sl-option
                            >
                          `
                        )
                  }
                </sl-select>`
          }
          ${
            this.unconfirmed.length
              ? html`<sl-alert variant="warning" open role="alert">
                  Could not confirm these invitations. Check pending invitations
                  before sending again.
                  <ul>
                    ${this.unconfirmed.map((email) => html`<li>${email}</li>`)}
                  </ul>
                </sl-alert>`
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
          ?disabled=${this.isLoading || this.loadFailed || this.reviewAccess}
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
