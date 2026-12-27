import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  checkCodexSignIn,
  startCodexSignIn,
  type CodexSignInCode,
} from '../api';
import { consoleDialogStyles } from '../styles/console-dialog';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';

/**
 * Sign a stored Codex login in again.
 *
 * OpenAI hands out a short code; the person enters it on OpenAI's own page,
 * and Preloop collects the login. No password is typed here. Closing the
 * dialog changes nothing about the stored login.
 *
 * @fires signed-in - The new login is stored.
 */
@customElement('codex-sign-in')
export class CodexSignIn extends LitElement {
  /** The stored login (credential secret) to renew. */
  @property({ attribute: 'login-id' }) loginId = '';

  @state() private open = false;
  @state() private code?: CodexSignInCode;
  @state() private error = '';
  private timer?: number;
  /** Rises when the dialog closes, so a late answer is ignored. */
  private attempt = 0;

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: inline-block;
      }
      ol {
        margin: 0;
        padding-left: 20px;
      }
      li + li {
        margin-top: 16px;
      }
      .code {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-top: 4px;
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-large);
      }
      a {
        color: var(--console-link-color, var(--sl-color-primary-700));
      }
      .waiting {
        margin: 16px 0 0;
        color: var(--sl-color-neutral-600);
      }
    `,
  ];

  disconnectedCallback(): void {
    this.stop();
    super.disconnectedCallback();
  }

  private stop(): void {
    this.attempt++;
    window.clearTimeout(this.timer);
    this.open = false;
    this.code = undefined;
    this.error = '';
  }

  private async start(): Promise<void> {
    window.clearTimeout(this.timer);
    const attempt = ++this.attempt;
    this.open = true;
    this.code = undefined;
    this.error = '';
    try {
      const code = await startCodexSignIn(this.loginId);
      if (attempt !== this.attempt) return;
      this.code = code;
      this.schedule(attempt);
    } catch (error) {
      if (attempt === this.attempt) this.fail(error);
    }
  }

  private schedule(attempt: number): void {
    this.timer = window.setTimeout(
      () => void this.check(attempt),
      (this.code?.interval ?? 5) * 1000
    );
  }

  private async check(attempt: number): Promise<void> {
    if (!this.code || attempt !== this.attempt) return;
    try {
      const { status } = await checkCodexSignIn(this.loginId, this.code.handle);
      if (attempt !== this.attempt) return;
      if (status !== 'done') {
        this.schedule(attempt);
        return;
      }
      this.stop();
      this.dispatchEvent(
        new CustomEvent('signed-in', { bubbles: true, composed: true })
      );
    } catch (error) {
      if (attempt === this.attempt) this.fail(error);
    }
  }

  private fail(error: unknown): void {
    this.code = undefined;
    this.error =
      error instanceof Error ? error.message : 'The sign-in did not finish.';
  }

  private renderSteps(code: CodexSignInCode) {
    return html`<ol>
        <li>
          Copy this code
          <div class="code">
            <span data-code>${code.user_code}</span>
            <sl-copy-button
              value=${code.user_code}
              copy-label="Copy code"
            ></sl-copy-button>
          </div>
        </li>
        <li>
          <a href=${code.verification_url} target="_blank" rel="noopener"
            >Open OpenAI's sign-in page</a
          >
          and enter it with the ChatGPT account of this subscription.
        </li>
      </ol>
      <p class="waiting" role="status">
        Waiting for you to finish on OpenAI's page. This closes by itself.
      </p>`;
  }

  render() {
    return html`<sl-button
        size="small"
        variant="primary"
        @click=${() => void this.start()}
        >Sign in again</sl-button
      >
      ${
        this.open
          ? html`<sl-dialog
              open
              label="Sign in to Codex again"
              @sl-request-close=${() => this.stop()}
            >
              ${this.error ? html`<sl-alert open variant="danger">${this.error}</sl-alert>` : nothing}
              ${
                this.code
                  ? this.renderSteps(this.code)
                  : this.error
                    ? nothing
                    : html`<p role="status">Asking OpenAI for a code.</p>`
              }
              <sl-button slot="footer" @click=${() => this.stop()}
                >Cancel</sl-button
              >
              ${
                this.error
                  ? html`<sl-button
                      slot="footer"
                      variant="primary"
                      @click=${() => void this.start()}
                      >Get a new code</sl-button
                    >`
                  : nothing
              }
            </sl-dialog>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'codex-sign-in': CodexSignIn;
  }
}
