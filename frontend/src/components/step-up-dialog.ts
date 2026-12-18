import { LitElement, html, css, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import { mfaRequest, mfaMessage, storeMfaTokens } from '../services/mfa';
import { signInWithPasskey } from '../services/passkeys';
import { fetchWithAuth, sameTokenMembership } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { Router } from '../router';

@customElement('step-up-dialog')
export class StepUpDialog extends LitElement {
  @state() private methods: string[] = [];
  @state() private open = false;
  @state() private busy = false;
  @state() private code = '';
  @state() private error = '';
  private resolve: ((verified: boolean) => void) | null = null;
  private generation = 0;
  private activeSession?: () => boolean;

  get sessionCurrent(): boolean {
    return !!this.activeSession?.();
  }

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: contents;
      }
      form {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      p {
        color: var(--console-meta-color);
      }
    `,
  ];

  ask(methods: string[]): Promise<boolean> {
    this.finish(false);
    const access = localStorage.getItem('accessToken');
    const refresh = localStorage.getItem('refreshToken');
    this.activeSession = () =>
      !!access &&
      localStorage.getItem('accessToken') === access &&
      localStorage.getItem('refreshToken') === refresh;
    this.methods = methods;
    this.open = true;
    this.error = this.code = '';
    return new Promise((resolve) => {
      this.resolve = resolve;
    });
  }

  /**
   * Close the prompt and settle the caller only once it is off screen, so a
   * dialog the retried action opens (a one-time API key, for example) never
   * shares the screen with "Confirm it’s you".
   */
  private finish(verified: boolean): void {
    this.generation++;
    const resolve = this.resolve;
    this.resolve = null;
    this.activeSession = undefined;
    const dialog = this.shadowRoot?.querySelector('sl-dialog');
    const showing = this.open && !!dialog?.open;
    this.open = false;
    this.code = '';
    if (!resolve) return;
    if (!showing) {
      resolve(verified);
      return;
    }
    let settled = false;
    const settle = () => {
      if (settled) return;
      settled = true;
      dialog!.removeEventListener('sl-after-hide', settle);
      resolve(verified);
    };
    dialog!.addEventListener('sl-after-hide', settle);
    // Fallback if the element is detached before its hide animation ends.
    setTimeout(settle, 2000);
  }

  private async verify(method: 'totp' | 'passkey'): Promise<void> {
    if (this.busy) return;
    if (!this.sessionCurrent) return this.finish(false);
    this.busy = true;
    this.error = '';
    const generation = this.generation;
    try {
      let data;
      if (method === 'totp') {
        data = await mfaRequest('step-up', { code: this.code });
      } else {
        const response = await fetchWithAuth(
          `${REST_API_PREFIX}/auth/users/me`
        );
        if (!response.ok)
          throw new Error('Could not read the current account.');
        const user = await response.json();
        if (generation !== this.generation) return;
        if (!this.sessionCurrent) return this.finish(false);
        data = await signInWithPasskey(
          user.account_id,
          true,
          () => generation === this.generation && this.sessionCurrent
        );
      }
      if (generation !== this.generation) return;
      // A late proof must never restore a signed-out or superseded session.
      if (
        !this.sessionCurrent ||
        !sameTokenMembership(
          localStorage.getItem('accessToken'),
          data.access_token
        )
      )
        return this.finish(false);
      storeMfaTokens(data);
      this.finish(true);
    } catch (error) {
      if (generation !== this.generation) return;
      if (!this.sessionCurrent) return this.finish(false);
      this.error = mfaMessage(error);
    } finally {
      this.busy = false;
      this.code = '';
    }
  }

  private sso(): void {
    if (!this.sessionCurrent) return this.finish(false);
    const token = localStorage.getItem('accessToken');
    try {
      const claims = JSON.parse(
        atob((token?.split('.')[1] || '').replace(/-/g, '+').replace(/_/g, '/'))
      );
      const connection = claims.sso_connection_id;
      if (typeof connection !== 'string' || !/^[\da-f-]{36}$/i.test(connection))
        throw new Error();
      localStorage.setItem(
        'loginRedirect',
        location.pathname + location.search
      );
      window.location.assign(
        `${REST_API_PREFIX}/auth/sso/${encodeURIComponent(connection)}/start`
      );
    } catch {
      this.error = 'Sign in again through your identity provider.';
    }
  }

  render() {
    return html`<sl-dialog
      label="Confirm it’s you"
      ?open=${this.open}
      @sl-after-hide=${(event: Event) => {
        // Escape or the close button; a close we started has open=false.
        if (event.target === event.currentTarget && this.open)
          this.finish(false);
      }}
    >
      <p>Confirm your identity to continue this action.</p>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.methods.includes('totp')
          ? html`<form
              @submit=${(e: Event) => {
                e.preventDefault();
                void this.verify('totp');
              }}
            >
              <sl-input
                label="Authenticator code"
                autocomplete="one-time-code"
                inputmode="numeric"
                maxlength="6"
                .value=${this.code}
                @sl-input=${(e: Event) => {
                  this.code = (e.target as HTMLInputElement).value;
                }}
                required
              ></sl-input
              ><sl-button type="submit" variant="primary" ?loading=${this.busy}
                >Verify code</sl-button
              >
            </form>`
          : nothing
      }
      ${this.methods.includes('passkey') ? html`<sl-button ?disabled=${this.busy} @click=${() => this.verify('passkey')}>Use a passkey</sl-button>` : nothing}
      ${this.methods.includes('sso') ? html`<sl-button @click=${this.sso}>Continue with single sign-on</sl-button>` : nothing}
      ${
        this.methods.includes('login')
          ? html`<sl-button
              @click=${() => {
                localStorage.setItem(
                  'loginRedirect',
                  location.pathname + location.search
                );
                this.finish(false);
                Router.go('/login');
              }}
              >Sign in again</sl-button
            >`
          : nothing
      }
      ${
        this.methods.includes('enroll')
          ? html`<p>
                Set up an authenticator app or passkey in Security settings
                first.
              </p>
              <sl-button
                @click=${() => {
                  this.finish(false);
                  Router.go('/console/settings/security');
                }}
                >Open Security settings</sl-button
              >`
          : nothing
      }
      <sl-button slot="footer" @click=${() => this.finish(false)}
        >Cancel</sl-button
      >
    </sl-dialog>`;
  }
}

let pending: Promise<boolean> | null = null;

/** One shared prompt; callers retry their own request once after it succeeds. */
export function requestStepUp(methods: string[]): Promise<boolean> {
  let dialog = document.querySelector<StepUpDialog>('step-up-dialog');
  if (pending) return dialog?.sessionCurrent ? pending : Promise.resolve(false);
  if (!dialog) {
    dialog = document.createElement('step-up-dialog') as StepUpDialog;
    document.body.append(dialog);
  }
  pending = dialog.ask(methods).finally(() => {
    pending = null;
  });
  return pending;
}
