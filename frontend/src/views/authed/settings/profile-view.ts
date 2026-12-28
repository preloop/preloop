import { memberName } from '../../../utils/member-name';
import { SettingsSections, settingsStyles } from './settings-sections';
import { isNewConsole } from '../../../utils/console-preferences';
import { ConsoleStatus } from '../../../controllers/console-status';
import { LitElement, html, css, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  getUserProfile,
  updateUserProfile,
  uploadAvatar,
  deleteAvatar,
  resendVerificationEmail,
  invalidateUserProfileCache,
  signOut,
  type UserProfile,
} from '../../../api';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../../components/user-avatar';
import consoleStyles from '../../../styles/console-styles.css?inline';
import '../../../components/view-header';

@customElement('profile-view')
export class ProfileView extends LitElement {
  private readonly sections = new SettingsSections(this, 'Personal');
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private user: UserProfile | null = null;

  @state()
  private fullName = '';

  @state() private username = '';
  @state() private email = '';
  @state() private signInRequired = false;

  @state()
  private updateProfileMessage = '';

  @state() private updatingProfile = false;

  @state()
  private avatarMessage = '';

  @state() private verificationMessage = '';
  @state() private sendingVerification = false;
  @state() private refreshingVerification = false;

  async connectedCallback() {
    super.connectedCallback();
    await this.loadAccountDetails();
  }

  async loadAccountDetails() {
    try {
      this.user = await getUserProfile();
      this.fullName = this.user?.full_name || '';
      this.username = this.user.username;
      this.email = this.user.email;
    } catch (error) {
      console.error('Failed to load account details', error);
      this.updateProfileMessage = 'Failed to load account details.';
    }
  }

  async handleUpdateProfile(event: Event) {
    event.preventDefault();
    if (this.updatingProfile || this.signInRequired) return;
    this.updatingProfile = true;
    this.updateProfileMessage = 'Updating profile…';
    // Commit the pending message before the result, including repeated failures.
    await this.updateComplete;
    try {
      const changes: { full_name: string; username?: string; email?: string } =
        { full_name: this.fullName };
      if (this.username !== this.user?.username)
        changes.username = this.username;
      if (this.email !== this.user?.email) changes.email = this.email;
      const previousEmail = this.user?.email;
      this.user = await updateUserProfile(changes);
      this.signInRequired =
        previousEmail?.trim().toLowerCase() !==
        this.user.email.trim().toLowerCase();
      this.updateProfileMessage = this.signInRequired
        ? 'Email updated. Sign in again and verify your new address. Your sessions in every account have ended.'
        : 'Profile updated successfully. These details are shared across your accounts.';
      if (this.signInRequired) {
        await signOut({
          serverSignOut: false,
          destination: '/login',
          navigate: () => {},
        });
      } else {
        window.dispatchEvent(
          new CustomEvent('auth-change', { bubbles: true, composed: true })
        );
      }
    } catch (error) {
      this.updateProfileMessage =
        error instanceof Error ? error.message : 'Failed to update profile.';
    } finally {
      this.updatingProfile = false;
    }
  }

  private async resendVerification() {
    if (!this.user || this.sendingVerification) return;
    this.sendingVerification = true;
    this.verificationMessage = '';
    try {
      this.verificationMessage = await resendVerificationEmail(this.user.email);
    } catch (error) {
      this.verificationMessage =
        error instanceof Error
          ? error.message
          : 'Failed to send verification email.';
    } finally {
      this.sendingVerification = false;
    }
  }

  private async refreshVerification() {
    if (this.refreshingVerification) return;
    this.refreshingVerification = true;
    this.verificationMessage = '';
    try {
      invalidateUserProfileCache();
      this.user = await getUserProfile();
      this.verificationMessage = this.user.email_verified
        ? 'Your email address is verified.'
        : 'Your email address is still awaiting verification. Open the link in your verification email, then check again.';
    } catch (error) {
      this.verificationMessage =
        error instanceof Error
          ? error.message
          : 'Failed to check verification status.';
    } finally {
      this.refreshingVerification = false;
    }
  }

  private _onAvatarFileSelected(event: Event) {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (file) {
      this._uploadAvatarFile(file);
    }
  }

  private async _uploadAvatarFile(file: File) {
    this.avatarMessage = '';
    try {
      const result = await uploadAvatar(file);
      if (this.user) {
        this.user = {
          ...this.user,
          avatar_url: result.avatar_url,
          avatar_source: result.avatar_source,
        };
      }
      this.avatarMessage = 'Avatar updated.';
      window.dispatchEvent(
        new CustomEvent('auth-change', { bubbles: true, composed: true })
      );
    } catch (error) {
      this.avatarMessage =
        error instanceof Error ? error.message : 'Failed to upload avatar.';
    }
  }

  private async _handleDeleteAvatar() {
    this.avatarMessage = '';
    try {
      await deleteAvatar();
      if (this.user) {
        this.user = {
          ...this.user,
          avatar_url: null,
          avatar_source: null,
        };
      }
      this.avatarMessage = 'Avatar removed.';
      window.dispatchEvent(
        new CustomEvent('auth-change', { bubbles: true, composed: true })
      );
    } catch (error) {
      this.avatarMessage = 'Failed to remove avatar.';
    }
  }

  private displayName() {
    return html`
      <sl-input
        label="Display name"
        .value="${this.fullName}"
        @sl-input="${(e: Event) =>
          (this.fullName = (e.target as HTMLInputElement).value)}"
      ></sl-input>
    `;
  }
  private avatarActions() {
    return html`<div class="avatar-actions">
      <sl-button
        size="small"
        @click=${() =>
          (
            this.renderRoot.querySelector('#avatar-input') as HTMLInputElement
          )?.click()}
      >
        Upload photo
      </sl-button>
      ${
        this.user?.avatar_url
          ? html`<sl-button
              size="small"
              variant="text"
              @click=${this._handleDeleteAvatar}
              >Remove</sl-button
            >`
          : ''
      }
      <input
        aria-label="Profile avatar image"
        id="avatar-input"
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif"
        style="display:none"
        @change=${this._onAvatarFileSelected}
      />
    </div>`;
  }

  render() {
    if (this.sections.landing) return this.sections.render();
    return html`
      <view-header
        headerText="Profile"
        width="narrow"
        description=${isNewConsole() ? 'Your display name appears on decisions across your accounts.' : ''}
      >
        ${
          isNewConsole()
            ? html`<sl-button
                slot="main-column"
                variant="primary"
                size="small"
                class="settings-button"
                ?disabled=${!this.user || this.signInRequired || this.updatingProfile}
                ?loading=${this.updatingProfile}
                @click=${() => this.renderRoot.querySelector('form')?.requestSubmit()}
                >Save profile</sl-button
              >`
            : ''
        }
      </view-header>
      <div class="column-layout ${isNewConsole() ? 'dashboard' : 'narrow'}">
        <div class="main-column">
          <div class="card">
            <div class="card-body">
              <div class="avatar-section">
                <user-avatar
                  .image=${this.user?.avatar_url || ''}
                  .label=${memberName(this.user) || ''}
                  .seed=${this.user?.username || ''}
                  .size=${80}
                ></user-avatar>
                ${
                  isNewConsole()
                    ? html`<details>
                        <summary>Picture options</summary>
                        ${this.avatarActions()}
                      </details>`
                    : this.avatarActions()
                }
                ${
                  this.avatarMessage
                    ? html`<p class="avatar-msg">${this.avatarMessage}</p>`
                    : ''
                }
              </div>

              <p>
                Your username, email, name and avatar are shared across your
                accounts. Changing email ends all sessions and requires
                verification.
              </p>
              ${this.signInRequired ? html`<a href="/login">Sign in with your updated identity</a>` : ''}
              <form @submit="${this.handleUpdateProfile}">
                ${isNewConsole() ? this.displayName() : ''}
                <sl-input
                  label="Username"
                  .value="${this.username}"
                  minlength="3"
                  maxlength="50"
                  required
                  ?disabled=${this.signInRequired}
                  @sl-input=${(e: Event) => (this.username = (e.target as HTMLInputElement).value)}
                ></sl-input>
                <sl-input
                  label="Email"
                  .value="${this.email}"
                  type="email"
                  required
                  ?disabled=${this.signInRequired}
                  @sl-input=${(e: Event) => (this.email = (e.target as HTMLInputElement).value)}
                ></sl-input>
                ${
                  this.user && !this.signInRequired
                    ? html`<div class="email-verification">
                        <p>
                          Email status:
                          <strong
                            >${this.user.email_verified ? 'Verified' : 'Not verified'}</strong
                          >
                        </p>
                        ${
                          !this.user.email_verified
                            ? html`<p>
                                  Open the link in your verification email to
                                  verify this address.
                                </p>
                                <sl-button
                                  type="button"
                                  data-testid="resend-verification"
                                  ?loading=${this.sendingVerification}
                                  ?disabled=${this.sendingVerification}
                                  @click=${this.resendVerification}
                                  >Resend verification email</sl-button
                                >
                                <sl-button
                                  type="button"
                                  data-testid="refresh-verification"
                                  ?loading=${this.refreshingVerification}
                                  ?disabled=${this.refreshingVerification}
                                  @click=${this.refreshVerification}
                                  >Check verification status</sl-button
                                >`
                            : ''
                        }
                        <p role="status" aria-live="polite">
                          ${this.verificationMessage}
                        </p>
                      </div>`
                    : ''
                }
                ${
                  isNewConsole()
                    ? ''
                    : html`
                        <sl-input
                          label="Full name"
                          .value="${this.fullName}"
                          @sl-input="${(e: Event) =>
                            (this.fullName = (
                              e.target as HTMLInputElement
                            ).value)}"
                        ></sl-input>
                        <sl-button
                          variant="primary"
                          type="submit"
                          ?disabled=${this.signInRequired || this.updatingProfile}
                          ?loading=${this.updatingProfile}
                          >Update profile</sl-button
                        >
                      `
                }
                <p
                  id="profile-update-status"
                  role="status"
                  aria-live="polite"
                  aria-atomic="true"
                >
                  ${this.updateProfileMessage}
                </p>
              </form>
            </div>
          </div>
        </div>
        ${
          isNewConsole()
            ? html`<aside class="settings-panel settings-links">
                <h2>Sign-in and delivery</h2>
                <a
                  class="settings-row"
                  href="/console/settings/personal/security"
                  >Security</a
                >
                <a
                  class="settings-row"
                  href="/console/settings/personal/notifications"
                  >Notifications</a
                >
                <div class="settings-body settings-meta">
                  Changing your email signs you out on all devices. Sign in
                  again to verify the new address.
                </div>
              </aside>`
            : ''
        }
      </div>
    `;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    settingsStyles,
    css`
      h2,
      h3 {
        margin: 0;
      }
      form {
        display: flex;
        flex-direction: column;
        gap: 1rem;
      }

      .email-verification sl-button {
        width: auto;
        margin: 0 0.5rem 0.5rem 0;
      }

      .dashboard .card {
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-medium);
      }
      .dashboard summary {
        cursor: pointer;
        padding: var(--sl-spacing-small);
      }
      .avatar-section {
        display: flex;
        align-items: center;
        gap: 1rem;
        margin-bottom: 1.5rem;
      }

      .avatar-actions {
        display: flex;
        flex-direction: column;
        gap: 0.25rem;
      }

      .avatar-msg {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      sl-input[readonly]::part(base) {
        background-color: var(--sl-color-neutral-100);
        color: var(--console-meta-color);
      }

      sl-input[readonly]::part(input) {
        cursor: not-allowed;
      }

      sl-button {
        width: 12em;
      }
    `,
  ];
}
