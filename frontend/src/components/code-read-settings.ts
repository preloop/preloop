import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { consoleDialogStyles } from '../styles/console-dialog';
import { showToast } from './confirm-dialog';
import { request } from './tool-directory';

interface ReadSettings {
  tools: { id: string; name: string; server: string }[];
  selected: string[];
  revision: string;
  locked: boolean;
  unavailable: number;
}

const path = '/mcp/code-reads';

@customElement('code-read-settings')
export class CodeReadSettings extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      sl-dialog {
        --width: 34rem;
      }
      p {
        margin: 0 0 1rem;
        line-height: 1.5;
      }
      .muted,
      small {
        color: var(--sl-color-neutral-600);
      }
      .list {
        max-height: 35vh;
        overflow: auto;
        margin: 0.75rem 0;
      }
      sl-checkbox {
        display: block;
        padding: 0.6rem 0.25rem;
        overflow-wrap: anywhere;
      }
      small {
        display: block;
        margin-top: 0.2rem;
      }
      .count {
        display: flex;
        justify-content: space-between;
        align-items: center;
      }
    `,
  ];
  @state() private page?: ReadSettings;
  @state() private selected = new Set<string>();
  @state() private filter = '';
  @state() private busy = false;
  @state() private failed = false;
  private readonly reader = getConsoleReaderIdentity();
  private readonly controller = new AbortController();

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this.checkReader);
    window.addEventListener('storage', this.checkReader);
    void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.controller.abort();
    window.removeEventListener('auth-change', this.checkReader);
    window.removeEventListener('storage', this.checkReader);
  }

  private close = (): void => {
    this.dispatchEvent(new CustomEvent('close'));
  };

  private checkReader = (): boolean => {
    if (!this.isConnected || this.reader !== getConsoleReaderIdentity()) {
      this.close();
      return false;
    }
    return true;
  };

  private async load(): Promise<void> {
    this.failed = false;
    this.filter = '';
    this.page = undefined;
    try {
      const page = await request<ReadSettings>(path, {
        signal: this.controller.signal,
        cache: 'no-store',
      });
      if (!this.checkReader()) return;
      this.selected = new Set(page.selected);
      this.page = page;
    } catch {
      this.failed = true;
    }
  }

  private async save(): Promise<void> {
    if (!this.page || this.page.locked || this.busy || !this.checkReader())
      return;
    this.busy = true;
    try {
      await request<ReadSettings>(path, {
        method: 'PUT',
        signal: this.controller.signal,
        body: JSON.stringify({
          revision: this.page.revision,
          selected: [...this.selected],
        }),
      });
      if (!this.checkReader()) return;
      this.close();
      showToast(
        this.selected.size
          ? 'Code Mode reads saved.'
          : 'Code Mode reads turned off.',
        'success'
      );
    } catch {
      this.failed = true;
    } finally {
      this.busy = false;
    }
  }

  protected render() {
    const page = this.page;
    const tools = page?.tools.filter((tool) =>
      (tool.server + ' ' + tool.name)
        .toLowerCase()
        .includes(this.filter.trim().toLowerCase())
    );
    const changed =
      page &&
      (page.unavailable > 0 ||
        page.selected.length !== this.selected.size ||
        page.selected.some((id) => !this.selected.has(id)));
    return html`<sl-dialog
      open
      label="Code Mode reads"
      @sl-request-close=${(event: Event) => {
        if (this.busy) event.preventDefault();
      }}
      @sl-after-hide=${(event: Event) => {
        if (event.target === event.currentTarget) this.close();
      }}
    >
      ${
        this.failed
          ? html`<p role="alert">
                Could not confirm your settings. Reload to see the latest
                selection.
              </p>
              <sl-button size="small" @click=${this.load}>Reload</sl-button>`
          : !page
            ? html`<p role="status">Loading read tools…</p>`
            : page.locked
              ? html`<p>
                  Your operator controls Code Mode on this installation. Account
                  selections do not apply.
                </p>`
              : html`<p>
                    Choose the tools scripts can read across this account. Each
                    call still needs the caller’s access and must pass your
                    rules.
                  </p>
                  <p class="muted">
                    Only verified built-ins and eligible MCP reads appear here.
                    REST services are excluded, even for GET requests. An MCP
                    tool must be marked read-only. Its operation name must start
                    with a read verb such as get or list, after any recognized
                    prefix. Conflicting write signals exclude it. Choose only
                    servers you trust to share data with each other.
                  </p>
                  ${page.unavailable ? html`<p role="status">Some saved reads are unavailable. Saving removes them from the selection.</p>` : nothing}
                  <sl-input
                    size="small"
                    aria-label="Filter by tool or server"
                    placeholder="Filter by tool or server"
                    @sl-input=${(event: Event) => (this.filter = (event.target as HTMLInputElement).value)}
                  ></sl-input>
                  <div class="list">
                    ${
                      tools?.length
                        ? tools.map(
                            (tool) =>
                              html`<sl-checkbox
                                ?checked=${this.selected.has(tool.id)}
                                ?disabled=${this.busy}
                                @sl-change=${(event: Event) => {
                                  const next = new Set(this.selected);
                                  if (
                                    (event.target as HTMLInputElement).checked
                                  )
                                    next.add(tool.id);
                                  else next.delete(tool.id);
                                  this.selected = next;
                                }}
                                >${tool.name}<small
                                  >${tool.server}</small
                                ></sl-checkbox
                              >`
                          )
                        : html`<p>No matching read tools.</p>`
                    }
                  </div>
                  <div class="count">
                    <span role="status"
                      >${this.selected.size ? this.selected.size + ' selected' : page.unavailable ? 'No active reads' : 'Off for this account'}</span
                    >
                    <sl-button
                      variant="text"
                      size="small"
                      ?disabled=${!this.selected.size || this.busy}
                      @click=${() => (this.selected = new Set())}
                      >Clear all</sl-button
                    >
                  </div>`
      }
      <sl-button slot="footer" ?disabled=${this.busy} @click=${this.close}
        >${page?.locked ? 'Close' : 'Cancel'}</sl-button
      >
      ${page && !page.locked && !this.failed ? html`<sl-button slot="footer" variant="primary" ?loading=${this.busy} ?disabled=${!changed} @click=${this.save}>Save changes</sl-button>` : nothing}
    </sl-dialog>`;
  }
}
