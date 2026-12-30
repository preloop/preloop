import {
  mfaMessage,
  storeMfaTokens,
  safeCliRedirect,
  takePendingMfaChallenge,
  takeRedirectMfaChallenge,
  enrollmentOnly,
  setSignInNotice,
  takeSignInNotice,
} from '../../services/mfa';
import { REST_API_PREFIX } from '../../api-path';
import { discoverSso, googleSsoStart } from '../../services/sso-api';
import { consumeLoginReturn } from '../../utils/login-return';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { Router } from '../../router';
import {
  ApiError,
  post,
  getFeatures,
  resendVerificationEmail,
} from '../../api';
import { formStyles } from '../../styles/form-styles';
import { STARTING_MESSAGE, untilStarted } from '../../utils/startup-retry';
import { hasCapability } from '../../capabilities';
import type { Membership } from '../../hierarchy-api';
import { getBrandConfig, isSelfHosted } from '../../brand-config';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../components/logo-component';
import { trackGoal } from '../../services/web-analytics';
import { passkeysSupported, signInWithPasskey } from '../../services/passkeys';
import { takeSessionEndNotice } from '../../services/session-end-notice';

const OAUTH_PROVIDER_CONFIG: Record<string, { label: string; icon: string }> = {
  github: { label: 'GitHub', icon: 'github' },
  google: { label: 'Google', icon: 'google' },
  gitlab: { label: 'GitLab', icon: 'gitlab' },
};

@customElement('login-view')
export class LoginView extends LitElement {
  @state()
  private error = '';
  @state() private mfaChallenge = '';
  @state() private mfaCode = '';
  @state() private useRecoveryCode = false;
  private targetAccountId: string | undefined;
  private cliMfaRedirect: string | null = null;

  private featureGeneration = 0;
  // Undefined while checking, null when email discovery is needed.
  @state() private googleStart: string | null | undefined;
  @state() private ssoEnabled = false;
  @state() private showOtherMethods = false;
  @state() private discovering = false;
  @state() private ssoEmail = '';
  @state() private ssoUrl: string | null = null;
  @state() private prefillUsername = '';
  private discoveryGeneration = 0;

  /** True while requests are repeated because the API is not up yet. */
  @state()
  private starting = false;

  @state()
  private successMessage = '';

  @state()
  private oauthProviders: string[] = [];

  @state()
  private registrationEnabled = true;

  @state()
  private passkeysEnabled = false;

  /**
   * The address to resend a verification link to, set only when the server
   * refused this sign-in with `email_not_verified`. Empty the rest of the
   * time, so the resend action does not exist on an instance that does not
   * require verification (that is every instance by default).
   */
  @state()
  private unverifiedEmail = '';

  @state()
  private resending = false;

  /** True while the username/password request is in flight. */
  @state()
  private submitting = false;

  /** Capability `multi_account` from /features (off in OSS). */
  private multiAccount = false;

  /**
   * Memberships to choose from after sign-in, set only when the person has
   * several accounts and none was used last. Null renders the sign-in form.
   */
  @state()
  private chooserMemberships: Membership[] | null = null;

  static styles = [
    formStyles,
    css`
      .success-message {
        background-color: #d4edda;
        color: #155724;
        border: 1px solid #c3e6cb;
        padding: 0.75rem 1.25rem;
        margin-bottom: 1rem;
        border-radius: 0.25rem;
        text-align: center;
      }

      /* The resend action sits inside the refusal it answers, so there is no
         question about which message it belongs to. */
      .resend-row {
        margin-top: 0.75rem;
      }

      .oauth-section {
        display: flex;
        flex-direction: column;
        gap: 0.75rem;
      }

      .oauth-button {
        width: 100%;
      }

      .oauth-button::part(base) {
        width: 100%;
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 0.5rem;
      }

      .divider {
        display: flex;
        align-items: center;
        margin: 1.5rem 0;
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-small);
      }

      .divider::before,
      .divider::after {
        content: '';
        flex: 1;
        border-bottom: 1px solid var(--sl-color-neutral-300);
      }

      .divider::before {
        margin-right: 0.75rem;
      }

      .divider::after {
        margin-left: 0.75rem;
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    // A notice left by a reloaded code step or a password change.
    const notice = takeSignInNotice();
    if (notice) this.successMessage = notice;
    this.mfaChallenge = takePendingMfaChallenge();
    const handoff = takeRedirectMfaChallenge();
    if (handoff) {
      this.mfaChallenge = handoff.challenge;
      this.cliMfaRedirect = handoff.cliRedirect;
    }
    const urlParams = new URLSearchParams(window.location.search);
    const target = urlParams.get('account_id');
    this.targetAccountId =
      target &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        target
      )
        ? target
        : undefined;
    const ended = takeSessionEndNotice();
    if (ended) this.successMessage = ended;
    if (this.targetAccountId)
      this.successMessage =
        'Sign in again for the selected account. Account owners can use their password or passkey for emergency access.';
    if (urlParams.get('sso_error') === 'sign_in_failed') {
      this.error =
        'Single sign-on failed. Try again or contact your account administrator.';
      const clean = new URL(window.location.href);
      clean.searchParams.delete('sso_error');
      window.history.replaceState({}, '', clean.pathname + clean.search);
    }
    if (urlParams.has('registered')) {
      this.successMessage =
        'Your account has been created successfully. Please sign in.';
      const url = new URL(window.location.href);
      url.searchParams.delete('registered');
      window.history.replaceState({}, document.title, url.pathname);
    }
    this._checkFeatures();
  }

  /** Send a request, waiting with a notice while the API still starts. */
  private async _untilStarted<T>(request: () => Promise<T>): Promise<T> {
    try {
      return await untilStarted(
        request,
        () => {
          this.starting = true;
        },
        () => this.isConnected
      );
    } finally {
      this.starting = false;
    }
  }

  private _renderStarting() {
    if (!this.starting) return nothing;
    return html`<div class="starting-message" role="status">
      <sl-spinner></sl-spinner> ${STARTING_MESSAGE}
    </div>`;
  }

  private async _checkFeatures(): Promise<void> {
    const generation = ++this.featureGeneration;
    this.googleStart = undefined;
    try {
      const features = await this._untilStarted(() => getFeatures());
      if (generation !== this.featureGeneration) return;
      const providers = features.features['oauth_providers'];
      this.oauthProviders = Array.isArray(providers) ? providers : [];
      this.registrationEnabled = features.features['registration'] !== false;
      this.passkeysEnabled =
        features.features['passkeys'] !== false && passkeysSupported();
      // The plugin flag (enterprise_sso) only says SSO can be set up.
      // sso_login is true only when a working connection exists.
      this.ssoEnabled = features.features['sso_login'] === true;
      this.multiAccount = hasCapability(features.features, 'multi_account');
      if (this.ssoEnabled && isSelfHosted()) {
        const start = await googleSsoStart();
        if (generation === this.featureGeneration) this.googleStart = start;
      } else {
        this.googleStart = null;
      }
    } catch (error) {
      if (generation !== this.featureGeneration) return;
      this.ssoEnabled = false;
      this.oauthProviders = [];
      // Fail open, matching the /register route guard.
      this.registrationEnabled = true;
      this.passkeysEnabled = false;
    }
  }

  private _navigateAfterLogin() {
    if (enrollmentOnly(localStorage.getItem('accessToken'))) {
      Router.go('/enroll-sign-in');
      return;
    }
    const redirectPath = consumeLoginReturn();
    if (redirectPath) {
      if (redirectPath.startsWith('/admin')) {
        // The admin dashboard is a separate SPA that the console's
        // client-side router cannot reach; do a hard navigation.
        window.location.href = redirectPath;
      } else {
        Router.go(redirectPath);
      }
    } else {
      Router.go('/console');
    }
  }

  /**
   * After tokens are stored: open the account chooser when the person has
   * several accounts and no last used one, otherwise continue as before.
   * Any failure here falls back to the normal redirect.
   */
  private async _continueAfterSignIn(data: object) {
    const lastActive = (data as { last_active_account_id?: unknown })
      .last_active_account_id;
    if (this.multiAccount && !lastActive && !this.targetAccountId) {
      try {
        const [{ getMemberships }] = await Promise.all([
          import('../../hierarchy-api'),
          import('../authed/hierarchy/account-login-chooser'),
        ]);
        const memberships = await getMemberships();
        if (memberships.length > 1) {
          this.chooserMemberships = memberships;
          return;
        }
      } catch {
        // No memberships endpoint: a single account, carry on.
      }
    }
    this._navigateAfterLogin();
  }

  private async handlePasskeySignIn() {
    this.error = '';
    try {
      const data = await signInWithPasskey(this.targetAccountId);
      localStorage.setItem('accessToken', data.access_token);
      if (data.refresh_token) {
        localStorage.setItem('refreshToken', data.refresh_token);
      }
      trackGoal('Login');
      window.dispatchEvent(
        new CustomEvent('auth-change', { bubbles: true, composed: true })
      );
      await this._continueAfterSignIn(data);
    } catch (error) {
      // A cancelled ceremony (user dismissed the prompt) is not an error
      // worth showing.
      const message =
        error instanceof Error ? error.message : 'Passkey sign-in failed';
      if (!message.includes('cancelled')) {
        this.error = message;
      }
      console.error('Passkey sign in failed', error);
    }
  }

  private async handleLogin(event: SubmitEvent) {
    event.preventDefault();
    // Enter in a field submits too, so the button's loading state alone does
    // not stop a second request on a slow server.
    if (this.submitting) return;
    const form = event.target as HTMLFormElement;
    const formData = new FormData(form);
    const username = formData.get('username') as string;
    const password = formData.get('password') as string;

    this.submitting = true;
    this.error = '';
    try {
      const data = await this._untilStarted(() =>
        post(REST_API_PREFIX + '/auth/token/json', {
          username,
          password,
          ...(this.targetAccountId ? { account_id: this.targetAccountId } : {}),
        })
      );

      localStorage.setItem('accessToken', data.access_token);
      // Without the refresh token in storage, refreshToken() cannot renew the
      // session and the user is hard-logged-out when the access token expires.
      if (data.refresh_token) {
        localStorage.setItem('refreshToken', data.refresh_token);
      }
      this.error = '';
      this.successMessage = '';
      // Returning-user conversion: distinguishes sign-ins from new signups.
      trackGoal('Login');
      window.dispatchEvent(
        new CustomEvent('auth-change', { bubbles: true, composed: true })
      );
      await this._continueAfterSignIn(data);
    } catch (error) {
      if (
        error instanceof ApiError &&
        error.code === 'mfa_required' &&
        typeof error.detail?.challenge_token === 'string'
      ) {
        this.mfaChallenge = error.detail.challenge_token;
        this.mfaCode = '';
        this.error = '';
        form.reset();
        return;
      }
      if (error instanceof Error) {
        this.error = error.message;
      } else {
        this.error = 'Invalid username or password';
      }
      // The password was right; the address is not verified yet. Say so and
      // offer the one action that fixes it, instead of leaving the person
      // retyping a password that already works.
      if (error instanceof ApiError && error.code === 'email_not_verified') {
        this.unverifiedEmail = this._resendTarget(error, username);
      } else {
        this.unverifiedEmail = '';
      }
      // The password was right, but this account requires a passkey. Point
      // at the one way in that works.
      if (
        error instanceof ApiError &&
        error.code === 'password_login_disabled'
      ) {
        this.error = 'This account signs in with a passkey';
        await this.updateComplete;
        this.renderRoot.querySelector<HTMLElement>('#passkey-sign-in')?.focus();
      }
      console.error('Sign in failed', error);
    } finally {
      this.submitting = false;
    }
  }

  /**
   * Where to send the new link.
   *
   * The server echoes the account's address on the refusal, which is the
   * reliable answer: the sign-in field may hold a username. Falling back to
   * what was typed still works when it was an address.
   */
  private _resendTarget(error: ApiError, typed: string): string {
    const fromServer = error.detail?.email;
    if (typeof fromServer === 'string' && fromServer.trim()) {
      return fromServer.trim();
    }
    return typed.includes('@') ? typed : '';
  }

  private async _handleResend() {
    if (!this.unverifiedEmail || this.resending) return;
    this.resending = true;
    try {
      this.successMessage = await resendVerificationEmail(this.unverifiedEmail);
      this.error = '';
      this.unverifiedEmail = '';
    } catch (error) {
      // Includes the rate limit: the server's sentence already says to wait.
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not send another verification email. Try again shortly.';
    } finally {
      this.resending = false;
    }
  }

  updated(changed: PropertyValues): void {
    super.updated(changed);
    // Remember only that a code step is open, so a reload can say why the
    // password form is back. The challenge itself is never stored.
    if (changed.has('mfaChallenge'))
      setSignInNotice(this.mfaChallenge ? 'mfa_restarted' : null);
  }

  disconnectedCallback(): void {
    this.featureGeneration++;
    this.discoveryGeneration++;
    this.discovering = false;
    this.ssoUrl = null;
    super.disconnectedCallback();
  }

  private async _discoverSso(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (this.discovering) return;
    const input =
      this.renderRoot.querySelector<HTMLInputElement>('input[name=email]');
    if (!input?.reportValidity()) return;
    const email = input.value.trim();
    const generation = ++this.discoveryGeneration;
    this.ssoEmail = email;
    this.discovering = true;
    this.error = '';
    try {
      const url = await discoverSso(email);
      if (!this.isConnected || generation !== this.discoveryGeneration) return;
      this.ssoUrl = url;
      if (!url) {
        // No provider for this domain: go straight to the password form
        // with the email filled in, so the user is not sent round again.
        this.prefillUsername = email;
        this.showOtherMethods = true;
      }
    } catch (error) {
      if (this.isConnected && generation === this.discoveryGeneration)
        this.error =
          error instanceof Error
            ? error.message
            : 'Unable to check single sign-on.';
    } finally {
      if (generation === this.discoveryGeneration) this.discovering = false;
    }
  }

  private _continueSso(): void {
    // The SPA router intercepts even the anchor inside an sl-button with href.
    // Load the validated discovery URL as a document so the browser sends Referer.
    if (this.ssoUrl) window.location.assign(this.ssoUrl);
  }

  private _renderEmailFirst() {
    return html`
      ${this.successMessage ? html`<div class="success-message" role="status">${this.successMessage}</div>` : nothing}
      ${this._renderStarting()}
      ${this.error ? html`<div class="error-message" role="alert">${this.error}</div>` : nothing}
      ${this._renderSsoAction()}
      <sl-button
        id="other-sign-in-methods"
        variant="text"
        ?disabled=${this.discovering}
        @click=${async () => {
          this.showOtherMethods = true;
          this.error = '';
          await this._focusMethod('#username');
        }}
        >Use another sign-in method</sl-button
      >
    `;
  }

  private async _focusMethod(selector: string): Promise<void> {
    await this.updateComplete;
    const target = this.renderRoot.querySelector<HTMLElement>(selector);
    if (target instanceof LitElement) await target.updateComplete;
    target?.focus();
  }

  private _renderSsoAction() {
    if (this.googleStart === undefined)
      return html`<div role="status">Checking single sign-on…</div>`;
    if (this.googleStart)
      return html`
        <sl-button
          id="google-sso"
          type="button"
          variant="primary"
          size="large"
          style="width: 100%"
          @click=${() => {
            // An href would let the SPA router intercept the start request.
            if (this.googleStart) window.location.assign(this.googleStart);
          }}
        >
          <sl-icon name="google" slot="prefix" aria-hidden="true"></sl-icon>
          Sign in with Google
        </sl-button>
      `;
    return html`
      <form id="sso-discovery-form" @submit=${this._discoverSso}>
        <div class="form-group">
          <label for="sso-email">Email address</label>
          <input
            id="sso-email"
            name="email"
            type="email"
            autocomplete="email"
            required
            .value=${this.ssoEmail}
            ?disabled=${this.discovering}
            @input=${() => {
              this.ssoUrl = null;
              this.error = '';
            }}
            style="box-sizing:border-box;width:100%;font:inherit;padding:0.75rem;border:1px solid var(--console-hairline);border-radius:var(--sl-border-radius-small);background:var(--console-page);color:var(--sl-color-neutral-900);"
          />
        </div>
        ${this.ssoUrl ? html`<sl-button id="continue-sso" type="button" @click=${this._continueSso} variant="primary" style="width:100%">Continue with SSO</sl-button>` : html`<sl-button type="submit" variant="primary" style="width:100%" ?loading=${this.discovering}>Continue</sl-button>`}
      </form>
    `;
  }

  private _renderPasskeyButton() {
    if (!this.passkeysEnabled) return nothing;
    return html`
      <sl-button
        id="passkey-sign-in"
        class="oauth-button"
        variant="default"
        size="large"
        @click=${this.handlePasskeySignIn}
      >
        <sl-icon name="fingerprint" slot="prefix"></sl-icon>
        Sign in with passkey
      </sl-button>
    `;
  }

  private _renderOAuthButtons() {
    if (this.oauthProviders.length === 0 && !this.passkeysEnabled)
      return nothing;

    return html`
      <div class="oauth-section">
        ${this._renderPasskeyButton()}
        ${this.oauthProviders.map((provider) => {
          const config = OAUTH_PROVIDER_CONFIG[provider];
          if (!config) return nothing;
          return html`
            <sl-button
              class="oauth-button"
              variant="default"
              size="large"
              @click=${() => {
                window.location.href = `${REST_API_PREFIX}/auth/oauth/${provider}/authorize`;
              }}
            >
              <sl-icon name="${config.icon}" slot="prefix"></sl-icon>
              Sign in with ${config.label}
            </sl-button>
          `;
        })}
      </div>
      <!-- The backend signs in by username only, so the divider must not
           promise an email sign-in that would then fail as a bad password. -->
      <div class="divider">or sign in with your username</div>
    `;
  }

  render() {
    return html`
      <div class="container">
        <div class="logo">
          <a href="/">
            <logo-component></logo-component>
          </a>
        </div>
        <div class="form-container">
          <h2>Sign in to ${getBrandConfig().name}</h2>
          ${
            this.chooserMemberships
              ? html`<account-login-chooser
                  .memberships=${this.chooserMemberships}
                  .navigate=${() => this._navigateAfterLogin()}
                ></account-login-chooser>`
              : this._renderSignInForm()
          }
        </div>
      </div>
    `;
  }

  private async verifyMfa(event: Event): Promise<void> {
    event.preventDefault();
    if (this.submitting) return;
    this.submitting = true;
    this.error = '';
    try {
      const data = await post(`${REST_API_PREFIX}/auth/mfa/verify`, {
        challenge_token: this.mfaChallenge,
        ...(this.cliMfaRedirect
          ? { cli_redirect_uri: this.cliMfaRedirect }
          : {}),
        [this.useRecoveryCode ? 'recovery_code' : 'code']: this.mfaCode,
      });
      const verifiedCallback = safeCliRedirect(data.cli_redirect_uri ?? null);
      if (this.cliMfaRedirect && !verifiedCallback) {
        throw new Error('The CLI sign-in could not be verified. Start again.');
      }
      if (verifiedCallback) {
        const callback = new URL(verifiedCallback);
        callback.searchParams.set('access_token', data.access_token);
        callback.searchParams.set('refresh_token', data.refresh_token);
        callback.searchParams.set('token_type', 'Bearer');
        this.mfaChallenge = this.mfaCode = '';
        this._completeCliMfa(callback.href);
        return;
      }
      storeMfaTokens(data);
      this.mfaChallenge = this.mfaCode = '';
      window.dispatchEvent(
        new CustomEvent('auth-change', { bubbles: true, composed: true })
      );
      await this._continueAfterSignIn(data);
    } catch (error) {
      this.error = mfaMessage(error);
      // The authenticator cannot be checked here; offer the recovery path.
      if (error instanceof ApiError && error.code === 'factor_unreadable')
        this.useRecoveryCode = true;
    } finally {
      this.submitting = false;
      this.mfaCode = '';
    }
  }

  private _completeCliMfa(url: string): void {
    window.location.assign(url);
  }

  private _renderSignInForm() {
    if (this.mfaChallenge)
      return html` <p>Confirm your sign-in</p>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        <form @submit=${this.verifyMfa}>
          <sl-input
            label=${this.useRecoveryCode ? 'Recovery code' : 'Authenticator code'}
            inputmode=${this.useRecoveryCode ? 'text' : 'numeric'}
            autocomplete="one-time-code"
            maxlength=${this.useRecoveryCode ? '11' : '6'}
            .value=${this.mfaCode}
            @sl-input=${(e: Event) => {
              this.mfaCode = (e.target as HTMLInputElement).value;
            }}
            required
          ></sl-input>
          <sl-button type="submit" variant="primary" ?loading=${this.submitting}
            >Verify</sl-button
          >
        </form>
        <sl-button
          variant="text"
          @click=${() => {
            this.useRecoveryCode = !this.useRecoveryCode;
            this.mfaCode = '';
          }}
          >${this.useRecoveryCode ? 'Use an authenticator code' : 'Use a recovery code'}</sl-button
        >
        <sl-button
          variant="text"
          @click=${() => {
            this.mfaChallenge = this.mfaCode = this.error = '';
            this.cliMfaRedirect = null;
          }}
          >Start again</sl-button
        >`;
    if (this.ssoEnabled && !this.showOtherMethods)
      return this._renderEmailFirst();
    return html`
      ${
        this.successMessage
          ? html`<div class="success-message">${this.successMessage}</div>`
          : ''
      }
      ${this._renderStarting()}
      ${
        this.error
          ? html`<div class="error-message" role="alert">
              ${this.error}
              ${
                this.unverifiedEmail
                  ? html`<div class="resend-row">
                      <sl-button
                        id="resend-verification"
                        size="small"
                        variant="default"
                        ?loading=${this.resending}
                        @click=${this._handleResend}
                      >
                        Send a new verification email
                      </sl-button>
                    </div>`
                  : nothing
              }
            </div>`
          : ''
      }
      ${
        this.ssoEnabled
          ? html`<sl-button
              variant="text"
              @click=${async () => {
                this.showOtherMethods = false;
                this.error = '';
                this.ssoUrl = null;
                // After a miss, ask for a different address instead of
                // offering the one that just had no provider.
                if (this.prefillUsername) {
                  this.ssoEmail = '';
                  this.prefillUsername = '';
                }
                await this._focusMethod('#google-sso, #sso-email');
              }}
              >${
                this.prefillUsername
                  ? 'Try a different email for single sign-on'
                  : 'Use single sign-on'
              }</sl-button
            >`
          : nothing
      }
      ${this._renderOAuthButtons()}
      <form
        @submit=${this.handleLogin}
        @sl-input=${() => {
          // A slow feature response must not replace a password being entered.
          if (!this.ssoEnabled && isSelfHosted()) this.showOtherMethods = true;
        }}
      >
        <div class="form-group">
          <sl-input
            label="Username"
            id="username"
            name="username"
            autocomplete="username"
            .value=${this.prefillUsername}
            required
          ></sl-input>
        </div>
        <div class="form-group">
          <sl-input
            type="password"
            label="Password"
            id="password"
            name="password"
            autocomplete="current-password"
            required
            password-toggle
          ></sl-input>
        </div>
        <div class="form-actions">
          <sl-button
            type="submit"
            variant="primary"
            style="width: 100%;"
            ?loading=${this.submitting}
            >Sign in</sl-button
          >
        </div>
        <div class="form-links">
          <a href="/forgot-password">Forgot password?</a>
          ${
            this.registrationEnabled
              ? html` &middot; <a href="/register">Create account</a>`
              : nothing
          }
        </div>
      </form>
    `;
  }
}
