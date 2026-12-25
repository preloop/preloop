import { LitElement, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { ApiError, createUser } from '../api';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import { accessChanged } from '../services/people-access';
import { accessStyles } from './access-request-dialog';

/** Name every missing required field, in form order. */
export function missingFields(values: {
  username: string;
  email: string;
  password: string;
}): string[] {
  return [
    values.username.trim() ? '' : 'a username',
    values.email.trim() ? '' : 'an email',
    values.password ? '' : 'a password',
  ].filter(Boolean);
}

/**
 * Create a member account directly, with a password, for accounts that do
 * not invite by email. Same request and permission as the old members page;
 * the new account starts with the account default role.
 */
@customElement('member-create-dialog')
export class MemberCreateDialog extends LitElement {
  static styles = accessStyles;
  @state() private username = '';
  @state() private email = '';
  @state() private fullName = '';
  @state() private password = '';
  @state() private error = '';
  @state() private planLimit = false;
  @state() private busy = false;
  private session = currentConsoleSession();

  protected async firstUpdated(): Promise<void> {
    // An initially open Shoelace dialog skips its initial focus event.
    const dialog = this.renderRoot.querySelector('sl-dialog')!;
    await dialog.updateComplete;
    if (this.isConnected && !this.session?.cache.disposed) await dialog.show();
  }

  private close(): void {
    this.dispatchEvent(new CustomEvent('member-create-close'));
  }

  private async save(): Promise<void> {
    if (
      this.busy ||
      !this.isConnected ||
      !this.session?.enabled ||
      this.session.cache.disposed ||
      !hasPermission(this.session.permissions, 'manage_users')
    )
      return;
    const missing = missingFields({
      username: this.username,
      email: this.email,
      password: this.password,
    });
    if (missing.length) {
      this.error = `Enter ${missing.join(', ').replace(/, ([^,]*)$/, ' and $1')}.`;
      return;
    }
    this.busy = true;
    this.error = '';
    this.planLimit = false;
    try {
      const user = await createUser({
        username: this.username.trim(),
        email: this.email.trim(),
        password: this.password,
        ...(this.fullName.trim() ? { full_name: this.fullName.trim() } : {}),
      });
      if (!this.isConnected || this.session.cache.disposed) return;
      accessChanged();
      this.dispatchEvent(
        new CustomEvent('member-created', { detail: user.id })
      );
    } catch (error) {
      this.planLimit = error instanceof ApiError && error.status === 402;
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not create the account.';
    } finally {
      this.busy = false;
    }
  }

  private field(
    label: string,
    key: 'username' | 'email' | 'fullName' | 'password',
    type = 'text',
    required = true
  ) {
    return html`<label
      >${label}${required ? nothing : html` <small>Optional</small>`}
      <input
        type=${type}
        autocomplete=${type === 'password' ? 'new-password' : 'off'}
        ?required=${required}
        aria-invalid=${required && this.error && !this[key] ? 'true' : 'false'}
        .value=${this[key]}
        @input=${(e: Event) => {
          this[key] = (e.target as HTMLInputElement).value;
        }}
    /></label>`;
  }

  render() {
    return html`<sl-dialog
      label="Create a member account"
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      <span slot="label" tabindex="-1" class="title"
        >Create a member account</span
      >
      <p class="meta">
        For people who will sign in with a password. To let someone choose their
        own, invite them by email instead.
      </p>
      ${
        this.error
          ? html`<p role="alert">
              ${this.error}
              ${
                this.planLimit
                  ? html`<a href=${consoleHref('/console/settings/plan')}
                      >Compare plans</a
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${this.field('Username', 'username')}
      ${this.field('Email', 'email', 'email')}
      ${this.field('Full name', 'fullName', 'text', false)}
      ${this.field('Password', 'password', 'password')}
      <div slot="footer" class="line">
        <sl-button size="small" ?disabled=${this.busy} @click=${this.close}
          >Cancel</sl-button
        >
        <sl-button
          style="margin-inline-start:auto"
          size="small"
          variant="primary"
          ?loading=${this.busy}
          @click=${() => void this.save()}
          >Create account</sl-button
        >
      </div>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'member-create-dialog': MemberCreateDialog;
  }
}
