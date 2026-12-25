import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { getInvitationLink } from '../api';
import { formatLocalDateTime } from '../utils/date';
import consoleStyles from '../styles/console-styles.css?inline';

/** Put text on the clipboard. False when the browser refuses it. */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** Ask the server for the join link and copy it. */
export async function copyInvitationLink(
  id: string
): Promise<{ url: string; expires_at: string; copied: boolean }> {
  const link = await getInvitationLink(id);
  return { ...link, copied: await copyText(link.url) };
}

/**
 * The join link of a pending invitation, for a server that cannot send email.
 * The link is a credential, so it is only requested when somebody asks for it.
 */
@customElement('invitation-link')
export class InvitationLink extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: grid;
        gap: var(--sl-spacing-x-small);
        justify-items: start;
      }
      p {
        margin: 0;
      }
      input {
        box-sizing: border-box;
        width: 100%;
        min-height: 2.25rem;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-surface);
        color: inherit;
        font: inherit;
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
    `,
  ];

  @property({ attribute: false }) invitationId = '';
  @property({ attribute: false }) email = '';
  @state() private url = '';
  @state() private expires = '';
  @state() private copied = false;
  @state() private busy = false;
  @state() private error = '';

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('invitationId')) {
      this.url = this.expires = this.error = '';
      this.copied = false;
    }
  }

  private async copy(): Promise<void> {
    if (this.busy) return;
    const id = this.invitationId;
    this.busy = true;
    this.error = '';
    try {
      const link = await copyInvitationLink(id);
      if (id !== this.invitationId) return;
      this.url = link.url;
      this.expires = link.expires_at;
      this.copied = link.copied;
      if (!link.copied) {
        await this.updateComplete;
        this.renderRoot.querySelector('input')?.select();
      }
    } catch (error) {
      if (id === this.invitationId)
        this.error =
          error instanceof Error ? error.message : 'Could not get the link.';
    } finally {
      this.busy = false;
    }
  }

  render() {
    return html`<sl-button
        variant="primary"
        size="small"
        ?loading=${this.busy}
        @click=${this.copy}
        >Copy invitation link</sl-button
      >
      ${
        this.url
          ? html`<input
                readonly
                aria-label="Invitation link"
                .value=${this.url}
                @focus=${(e: Event) => (e.target as HTMLInputElement).select()}
              />
              <p role="status">
                ${this.copied ? 'Link copied.' : 'Copy the link above.'} It
                works until ${formatLocalDateTime(this.expires)}.
              </p>`
          : nothing
      }
      <p class="meta">
        Whoever opens the link joins with this access. Send it only to
        ${this.email}.
      </p>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'invitation-link': InvitationLink;
  }
}
