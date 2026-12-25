import { SettingsSections, settingsStyles } from './settings-sections';
import { isNewConsole } from '../../../utils/console-preferences';
import { REST_API_PREFIX } from '../../../api-path';
import { ConsoleStatus } from '../../../controllers/console-status';
import { LitElement, html, css, unsafeCSS } from 'lit';
import { relativeTime } from '../../../utils/relative-time';
import { customElement, state } from 'lit/decorators.js';
import {
  CliSession,
  changePassword,
  fetchWithAuth,
  getFeatures,
  listCliSessions,
  signOut,
  revokeCliSession,
} from '../../../api';
import { confirmDialog } from '../../../components/confirm-dialog';
import {
  PasskeySummary,
  deletePasskey,
  getPasskeyOnly,
  listPasskeys,
  passkeysSupported,
  registerPasskey,
  setPasskeyOnly,
} from '../../../services/passkeys';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../../../styles/console-styles.css?inline';
import '../../../components/view-header';
import '../../../components/mfa-card';
import { notOffered } from '../../../components/read-failed';
import '../../../components/sign-in-policy-card';
import { setSignInNotice } from '../../../services/mfa';

@customElement('security-view')
export class SecurityView extends LitElement {
  private readonly sections = new SettingsSections(this);
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private currentPassword = '';

  @state()
  private newPassword = '';

  @state()
  private confirmNewPassword = '';

  @state()
  private changePasswordMessage = '';

  @state()
  private passkeys: PasskeySummary[] = [];

  @state()
  private passkeysEnabled = false;

  /** The passkeys could not be read, which is not the same as none. */
  @state()
  private passkeysFailed = false;

  @state()
  private passkeyMessage = '';

  @state()
  private passkeyBusy = false;

  /** Server state of passkey-only sign-in; null until loaded (or unavailable). */
  @state()
  private passkeyOnly: boolean | null = null;

  @state()
  private passkeyOnlyBusy = false;

  @state()
  private passkeyOnlyFailed = false;

  @state()
  private cliSessions: CliSession[] = [];

  @state()
  private cliSessionsLoaded = false;

  @state()
  private cliSessionsFailed = false;

  @state()
  private cliSessionMessage = '';

  connectedCallback() {
    super.connectedCallback();
    void this.loadPasskeys();
    void this.loadCliSessions();
  }

  private async loadCliSessions() {
    try {
      this.cliSessions = await listCliSessions();
      this.cliSessionsLoaded = true;
      this.cliSessionsFailed = false;
    } catch (error) {
      // A failed list must not break the security page. Only a server
      // without this list leaves the card out.
      this.cliSessionsLoaded = false;
      this.cliSessionsFailed = !notOffered(error);
    }
  }

  private async handleRevokeCliSession(session: CliSession) {
    const confirmed = await confirmDialog({
      title: 'Revoke CLI login',
      message: `Sign out the CLI on ${session.hostname || 'this unknown host'}?`,
      detail:
        'Its access and refresh tokens stop working at once. Other logins are not affected.',
      confirmLabel: 'Revoke',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    const id = session.id;
    this.cliSessionMessage = '';
    try {
      await revokeCliSession(id);
      this.cliSessions = this.cliSessions.filter((s) => s.id !== id);
      this.cliSessionMessage = 'CLI login revoked.';
    } catch (error) {
      this.cliSessionMessage =
        error instanceof Error ? error.message : 'Failed to revoke CLI login.';
    }
  }

  private renderCliSessions() {
    if (this.cliSessionsFailed) {
      return html`
        <div class="card" data-testid="cli-sessions">
          <div class="card-header">
            <h3 tabindex="-1" id="cli-logins">CLI logins</h3>
          </div>
          <div class="card-body">
            <read-failed
              message="Your CLI logins could not be loaded."
              .retry=${() => this.loadCliSessions()}
              .focusAfter=${() => this.heading('cli-logins')}
            ></read-failed>
          </div>
        </div>
      `;
    }
    if (!this.cliSessionsLoaded) {
      return '';
    }
    return html`
      <div class="card" data-testid="cli-sessions">
        <div class="card-header">
          <h3 tabindex="-1" id="cli-logins">CLI logins</h3>
        </div>
        <div class="card-body">
          <p>
            Each <code>preloop auth login</code> is listed here. Revoking one
            signs that CLI out on its next request; the others stay signed in.
          </p>
          ${
            this.cliSessions.length > 0
              ? html`
                  <ul class="passkey-list">
                    ${this.cliSessions.map(
                      (session) => html`
                        <li
                          class="passkey-item"
                          data-session-id="${session.id}"
                        >
                          <span>
                            ${session.hostname || 'Unknown host'}
                            <small>
                              ${session.user_agent || 'unknown client'}, last
                              used
                              ${relativeTime(session.last_seen_at, 'never')}
                            </small>
                          </span>
                          <sl-button
                            size="small"
                            variant="danger"
                            outline
                            data-testid="revoke-cli-session"
                            @click="${() =>
                              this.handleRevokeCliSession(session)}"
                            >Revoke</sl-button
                          >
                        </li>
                      `
                    )}
                  </ul>
                `
              : html`<p><em>No active CLI logins.</em></p>`
          }
          ${this.cliSessionMessage ? html`<p>${this.cliSessionMessage}</p>` : ''}
        </div>
      </div>
    `;
  }

  private heading(id: string): HTMLElement | null {
    return this.renderRoot.querySelector<HTMLElement>('#' + id);
  }

  private async loadPasskeys() {
    // A browser without passkeys has nothing to load or to try again.
    if (!passkeysSupported()) return;
    try {
      const features = await getFeatures();
      if (features.features['passkeys'] !== false) {
        this.passkeys = await listPasskeys();
        this.passkeysEnabled = true;
        void this.loadPasskeyOnly();
      }
      this.passkeysFailed = false;
    } catch (error) {
      // Passkey list failure must not break the security page.
      this.passkeysEnabled = false;
      this.passkeysFailed = !notOffered(error);
    }
  }

  private async loadPasskeyOnly() {
    try {
      this.passkeyOnly = (await getPasskeyOnly()).enabled;
      this.passkeyOnlyFailed = false;
    } catch (error) {
      // An older server has no setting: hide the switch, keep the card.
      this.passkeyOnly = null;
      this.passkeyOnlyFailed = !notOffered(error);
    }
  }

  private async handlePasskeyOnlyChange(event: Event) {
    const target = event.target as HTMLInputElement;
    const wanted = target.checked;
    this.passkeyMessage = '';
    this.passkeyOnlyBusy = true;
    try {
      this.passkeyOnly = await setPasskeyOnly(wanted);
      this.passkeyMessage = this.passkeyOnly
        ? 'A passkey is now required to sign in. Your other sessions have been signed out.'
        : 'Password sign-in is allowed again.';
    } catch (error) {
      target.checked = this.passkeyOnly === true;
      this.passkeyMessage =
        error instanceof Error
          ? error.message
          : 'Failed to change passkey sign-in setting.';
    } finally {
      this.passkeyOnlyBusy = false;
    }
  }

  private renderPasskeyOnly() {
    if (this.passkeyOnlyFailed) {
      return html`<div class="passkey-only">
        <read-failed
          data-testid="passkey-only-failed"
          message="Whether a passkey is required to sign in could not be loaded."
          .retry=${() => this.loadPasskeyOnly()}
          .focusAfter=${() => this.heading('passkeys')}
        ></read-failed>
      </div>`;
    }
    if (this.passkeyOnly === null) {
      return '';
    }
    const noPasskey = !this.passkeyOnly && this.passkeys.length === 0;
    const reason = noPasskey
      ? 'Add a passkey first.'
      : 'You may be asked to confirm your identity.';
    return html`
      <div class="passkey-only" data-testid="passkey-only">
        <sl-switch
          data-testid="passkey-only-switch"
          ?checked="${this.passkeyOnly}"
          ?disabled="${noPasskey || this.passkeyOnlyBusy}"
          @sl-change="${this.handlePasskeyOnlyChange}"
          >Require a passkey to sign in</sl-switch
        >
        <p class="help">
          Password, email link and social sign-in stop working for your account.
          If you lose every passkey, an administrator of this server has to
          restore password sign-in for you.
        </p>
        ${reason ? html`<p class="help" data-testid="passkey-only-reason">${reason}</p>` : ''}
      </div>
    `;
  }

  private async handleAddPasskey() {
    this.passkeyMessage = '';
    this.passkeyBusy = true;
    try {
      await registerPasskey();
      this.passkeys = await listPasskeys();
      this.passkeyMessage = 'Passkey registered.';
    } catch (error) {
      this.passkeyMessage =
        error instanceof Error ? error.message : 'Failed to register passkey.';
    } finally {
      this.passkeyBusy = false;
    }
  }

  private async handleDeletePasskey(id: string) {
    this.passkeyMessage = '';
    try {
      await deletePasskey(id);
      this.passkeys = this.passkeys.filter((p) => p.id !== id);
      this.passkeyMessage = 'Passkey removed.';
    } catch (error) {
      this.passkeyMessage =
        error instanceof Error ? error.message : 'Failed to remove passkey.';
    }
  }

  async handleChangePassword(event: Event) {
    event.preventDefault();

    if (this.newPassword.length < 8) {
      this.changePasswordMessage =
        'New password must be at least 8 characters.';
      return;
    }

    if (this.newPassword !== this.confirmNewPassword) {
      this.changePasswordMessage = 'New passwords do not match.';
      return;
    }
    try {
      await changePassword({
        current_password: this.currentPassword,
        new_password: this.newPassword,
      });
      this.changePasswordMessage = 'Password changed successfully.';
      // The change ends this session; the sign-in page says why.
      setSignInNotice('password_changed');
      this.currentPassword = '';
      this.newPassword = '';
      this.confirmNewPassword = '';
    } catch (error) {
      const errorMessage =
        error instanceof Error ? error.message : 'An unknown error occurred.';
      this.changePasswordMessage = `Failed to change password: ${errorMessage}`;
    }
  }

  /**
   * Revoke every JWT session for this user, then clear local credentials
   * the same way the header Sign out control does.
   */
  async handleSignOutEverywhere() {
    const confirmed = await confirmDialog({
      title: 'Sign out everywhere',
      message: 'Revoke every CLI and console session for this account?',
      detail:
        'You will need to sign in again on every device. API keys and runner tokens are not affected.',
      confirmLabel: 'Sign out everywhere',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    try {
      await fetchWithAuth(REST_API_PREFIX + '/auth/sessions/revoke-all', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
    } catch {
      // Local sign-out still proceeds. Other sessions stay valid if the
      // server was unreachable, matching the CLI offline path.
    }
    // revoke-all already ended every session server-side, including this
    // token, so a server sign out would only be rejected. Extensions see
    // that revocation through the revoke fan-out (H2), not the logout hook.
    await signOut({
      serverSignOut: false,
      navigate: (url) => this._navigate(url),
    });
  }

  private _navigate(url: string): void {
    window.location.assign(url);
  }

  private passwordForm() {
    return html`
      <div class="card">
        <div class="card-header">
          <h3>Change password</h3>
        </div>
        <div class="card-body">
          <form @submit="${this.handleChangePassword}">
            <sl-input
              type="password"
              label="Current password"
              .value="${this.currentPassword}"
              @sl-input="${(e: Event) =>
                (this.currentPassword = (e.target as HTMLInputElement).value)}"
              required
              password-toggle
            ></sl-input>
            <sl-input
              type="password"
              label="New password"
              .value="${this.newPassword}"
              @sl-input="${(e: Event) =>
                (this.newPassword = (e.target as HTMLInputElement).value)}"
              required
              minlength="8"
              password-toggle
            ></sl-input>
            <sl-input
              type="password"
              label="Confirm new password"
              .value="${this.confirmNewPassword}"
              @sl-input="${(e: Event) =>
                (this.confirmNewPassword = (
                  e.target as HTMLInputElement
                ).value)}"
              required
              password-toggle
            ></sl-input>
            <sl-button
              variant=${isNewConsole() ? 'default' : 'primary'}
              type="submit"
              >Change password</sl-button
            >
            ${
              this.changePasswordMessage
                ? html`<p>${this.changePasswordMessage}</p>`
                : ''
            }
          </form>
        </div>
      </div>
    `;
  }
  render() {
    return html`
      <view-header
        headerText="Security"
        width="narrow"
        description=${isNewConsole() ? 'Check single sign-on, your second factor and your API keys.' : ''}
      >
        ${
          isNewConsole() && this.passkeysEnabled
            ? html`<sl-button
                class="settings-button"
                slot="main-column"
                variant="primary"
                size="small"
                @click=${() => this.renderRoot.querySelector<HTMLElement>('#passkeys')?.focus()}
                >Manage passkeys</sl-button
              >`
            : ''
        }
      </view-header>
      <div class="column-layout ${isNewConsole() ? 'dashboard' : 'narrow'}">
        <div class="main-column">
          ${!isNewConsole() ? this.passwordForm() : ''}
          <mfa-card
            ?quiet=${isNewConsole()}
            id="second-factor"
            @factor-changed=${() => this.sections.refreshSecurity()}
          ></mfa-card>
          <sign-in-policy-card ?quiet=${isNewConsole()}></sign-in-policy-card>
          ${
            this.passkeysEnabled
              ? html`
                  <div class="card">
                    <div class="card-header">
                      <h3 tabindex="-1" id="passkeys">Passkeys</h3>
                    </div>
                    <div class="card-body">
                      <p>
                        Sign in without a password using your device's screen
                        lock, fingerprint, or security key.
                      </p>
                      ${
                        this.passkeys.length > 0
                          ? html`
                              <ul class="passkey-list">
                                ${this.passkeys.map(
                                  (passkey) => html`
                                    <li class="passkey-item">
                                      <span>
                                        ${passkey.name}
                                        <small>
                                          added
                                          ${relativeTime(passkey.created_at)}
                                        </small>
                                      </span>
                                      <sl-button
                                        size="small"
                                        variant="danger"
                                        outline
                                        @click="${() =>
                                          this.handleDeletePasskey(passkey.id)}"
                                        >Remove</sl-button
                                      >
                                    </li>
                                  `
                                )}
                              </ul>
                            `
                          : html`<p><em>No passkeys registered yet.</em></p>`
                      }
                      <sl-button
                        variant=${isNewConsole() ? 'default' : 'primary'}
                        ?loading="${this.passkeyBusy}"
                        @click="${this.handleAddPasskey}"
                        >Add passkey</sl-button
                      >
                      ${this.renderPasskeyOnly()}
                      ${
                        this.passkeyMessage
                          ? html`<p>${this.passkeyMessage}</p>`
                          : ''
                      }
                    </div>
                  </div>
                `
              : this.passkeysFailed
                ? html`
                    <div class="card" data-testid="passkeys-failed">
                      <div class="card-header">
                        <h3 tabindex="-1" id="passkeys">Passkeys</h3>
                      </div>
                      <div class="card-body">
                        <read-failed
                          message="Your passkeys could not be loaded."
                          .retry=${() => this.loadPasskeys()}
                          .focusAfter=${() => this.heading('passkeys')}
                        ></read-failed>
                      </div>
                    </div>
                  `
                : ''
          }
          ${isNewConsole() ? this.passwordForm() : ''}
          ${this.renderCliSessions()}
          <div class="sign-out-everywhere">
            <sl-button
              variant="danger"
              outline
              data-testid="sign-out-everywhere"
              @click="${this.handleSignOutEverywhere}"
              >Sign out everywhere</sl-button
            >
          </div>
        </div>
        <div class="side-column">
          ${isNewConsole() ? this.sections.security() : ''}
        </div>
      </div>
    `;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    settingsStyles,
    css`
      @media (max-width: 1023px) {
        .dashboard .side-column {
          order: -1;
        }
      }
      .dashboard .card,
      .dashboard mfa-card {
        display: block;
        padding: var(--sl-spacing-medium);
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--sl-border-radius-large);
      }
      .card-header {
        padding-bottom: 1rem;
        margin-bottom: 1rem;
      }
      h2,
      h3 {
        margin: 0;
      }
      form {
        display: flex;
        flex-direction: column;
        gap: 1rem;
      }

      sl-button {
        width: 12em;
      }

      .passkey-list {
        list-style: none;
        margin: 0 0 1rem 0;
        padding: 0;
      }

      .passkey-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 0.5rem 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .passkey-item sl-button {
        width: auto;
      }

      .passkey-item small {
        color: var(--console-meta-color);
        margin-left: 0.5rem;
      }

      .passkey-only {
        margin-top: var(--sl-spacing-large);
        padding-top: var(--sl-spacing-medium);
        border-top: 1px solid var(--console-hairline);
      }

      .passkey-only .help {
        margin: var(--sl-spacing-x-small) 0 0 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }

      .sign-out-everywhere {
        margin-top: var(--sl-spacing-large);
      }

      .sign-out-everywhere sl-button {
        width: auto;
      }
    `,
  ];
}
