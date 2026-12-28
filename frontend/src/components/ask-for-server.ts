import './server-asks';
import { css, html, nothing, type TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import type { CatalogServer } from '../api';
import {
  askForServer,
  SERVER_REQUESTS_CHANGED,
  type ServerRequest,
} from '../utils/server-requests';
import { showToast } from './confirm-dialog';
import { MCPServerForm } from './mcp-server-form';
import {
  focusTitle,
  request,
  toolsStyles,
  withMemberStates,
} from './tool-directory';

/**
 * The connect dialog of a person who may not connect a server: the same list,
 * then one line why instead of a sign-in. An admin answers in the Inbox.
 */
@customElement('ask-for-server')
export class AskForServer extends MCPServerForm {
  @state() private reason = '';
  @state() private sent?: ServerRequest;
  private readonly asking = new AbortController();

  static styles = [
    ...MCPServerForm.styles,
    ...toolsStyles,
    css`
      sl-input {
        margin: 0;
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
      .catalog-choices {
        margin-top: var(--sl-spacing-medium);
      }
      .catalog-card {
        overflow-wrap: anywhere;
      }
      .facts {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .facts small {
        color: var(--console-meta-color);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.connectionsNotice = 'Checking connections…';
    const { signal } = this.asking;
    void request<typeof this.existingServers>('/mcp-servers', {
      signal,
      cache: 'no-store',
    })
      .then((rows) => withMemberStates(rows, signal))
      .then((rows) => {
        if (signal.aborted) return;
        this.existingServers = rows;
        this.connectionsNotice = '';
      })
      .catch(() => {
        if (!signal.aborted)
          this.connectionsNotice = 'Could not check existing connections.';
      });
    void focusTitle(this);
  }

  disconnectedCallback(): void {
    this.asking.abort();
    super.disconnectedCallback();
  }

  protected get offersRestApi(): boolean {
    return false;
  }

  protected get catalogWords() {
    return {
      custom: 'Another server',
      customNote: 'Name it. Add its address if you know it.',
      missing: 'You can still ask for it below.',
      unavailable: 'The list is unavailable. You can still name a server.',
    };
  }

  protected _pickCatalog(entry: CatalogServer | null): void {
    super._pickCatalog(entry);
    this.serverName = entry?.name ?? this._search.trim();
    this.serverUrl = '';
    this.reason = '';
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(
          entry || this.serverName ? '[name="reason"]' : '[name="name"]'
        )
        ?.focus()
    );
  }

  private async send(): Promise<void> {
    if (this.isLoading) return;
    const name = this.serverName.trim();
    const reason = this.reason.trim();
    if (!name || !reason) {
      this.errorMessage = name
        ? 'Say in one line what you need it for.'
        : 'Name the server.';
      this.renderRoot
        .querySelector<HTMLElement>(name ? '[name="reason"]' : '[name="name"]')
        ?.focus();
      return;
    }
    this.isLoading = true;
    this.errorMessage = '';
    try {
      const url = this.serverUrl.trim();
      this.sent = await askForServer(
        this._catalogEntry
          ? { catalog_id: this._catalogEntry.id, reason }
          : { name, ...(url ? { url } : {}), reason }
      );
      window.dispatchEvent(new Event(SERVER_REQUESTS_CHANGED));
      void focusTitle(this);
    } catch (error) {
      this.errorMessage = (error as Error).message;
      if (!this.isConnected)
        showToast(`Could not ask for ${name}. ${this.errorMessage}`, 'danger');
    } finally {
      this.isLoading = false;
    }
  }

  private question(): unknown {
    const entry = this._catalogEntry;
    return html`${
        entry
          ? html`<p>
                ${entry.description}
                <a
                  href=${entry.docs_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  >About this server</a
                >
              </p>
              <div class="facts">${this._toolFacts(entry)}</div>`
          : html`<sl-input
                name="name"
                required
                label="Which server?"
                maxlength="100"
                .value=${this.serverName}
                @sl-input=${(e: Event) => (this.serverName = (e.target as HTMLInputElement).value)}
              ></sl-input>
              <sl-input
                name="url"
                type="url"
                label="Address, if you know it"
                placeholder="https://mcp.example.com/mcp"
                .value=${this.serverUrl}
                @sl-input=${(e: Event) => (this.serverUrl = (e.target as HTMLInputElement).value)}
              ></sl-input>`
      }
      <sl-input
        name="reason"
        required
        label="What do you need it for?"
        help-text="One line. An admin reads it in the Inbox."
        maxlength="300"
        .value=${this.reason}
        @sl-input=${(e: Event) => (this.reason = (e.target as HTMLInputElement).value)}
        @keydown=${(e: KeyboardEvent) => {
          if (e.key === 'Enter' && !e.isComposing) void this.send();
        }}
      ></sl-input>`;
  }

  render(): TemplateResult<1> {
    const { sent } = this;
    const title = sent
      ? 'Asked'
      : this._choosing
        ? 'Ask for a server'
        : `Ask for ${this._catalogEntry?.name ?? 'a server'}`;
    return html`<sl-dialog
      open
      data-console-form
      label=${title}
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        void focusTitle(this);
      }}
      @sl-request-close=${(e: Event) => {
        if (e.target !== e.currentTarget) return;
        e.preventDefault();
        this.closeModal();
      }}
    >
      <div
        class="fields"
        ?inert=${this.isLoading}
        @sl-input=${() => (this.errorMessage = '')}
      >
        ${
          sent
            ? html`<p role="status">
                An admin sees your request for ${sent.name} in the Inbox. The
                answer appears on this page and on your Home.
              </p>`
            : this._choosing
              ? html`<p>
                    Choose what you need. An admin connects it, or tells you why
                    not.
                  </p>
                  ${this._renderCatalog()}`
              : this.question()
        }
      </div>
      ${this.errorMessage ? html`<p role="alert">${this.errorMessage}</p>` : nothing}
      <footer slot="footer">
        ${
          sent
            ? html`<span></span
                ><sl-button
                  size="small"
                  variant="primary"
                  @click=${() => this.closeModal()}
                  >Done</sl-button
                >`
            : html`<sl-button
                  size="small"
                  ?disabled=${this.isLoading}
                  @click=${() => (this._choosing ? this.closeModal() : this._showCatalog())}
                  >${this._choosing ? 'Cancel' : 'Back'}</sl-button
                >${
                  this._choosing
                    ? nothing
                    : html`<sl-button
                        size="small"
                        variant="primary"
                        data-ask
                        ?loading=${this.isLoading}
                        @click=${() => void this.send()}
                        >Ask an admin</sl-button
                      >`
                }`
        }
      </footer>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'ask-for-server': AskForServer;
  }
}
