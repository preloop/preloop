import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import type { SlTextarea } from '@shoelace-style/shoelace';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, query, state } from 'lit/decorators.js';
import { getConnectionNote, updateConnectionNote } from '../api';
import { consoleDialogStyles } from '../styles/console-dialog';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';

const count = (value: number): string => value.toLocaleString('en-US');

/**
 * The account note every MCP client receives when it connects: a button and
 * its editor, shared by the Tools pages of both consoles. The host decides
 * who sees it.
 */
@customElement('connection-note')
export class ConnectionNote extends LitElement {
  @state() private open = false;
  @state() private saved?: string;
  @state() private draft = '';
  @state() private limit = 0;
  @state() private saving = false;
  @state() private failure = '';
  @state() private status = '';
  @query('sl-textarea') private field?: SlTextarea;
  private generation = 0;

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: inline-block;
      }
      sl-dialog {
        --width: 38rem;
        font-size: var(--console-text-body, 0.875rem);
        text-align: start;
        white-space: normal;
      }
      p {
        margin: 0 0 var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .help {
        color: var(--console-help-color);
        font-size: var(--sl-font-size-small);
        margin: var(--sl-spacing-small) 0 0;
      }
      .count {
        font-variant-numeric: tabular-nums;
      }
      sl-textarea::part(form-control-label) {
        font-size: inherit;
        margin-block-end: var(--sl-spacing-2x-small);
      }
      sl-skeleton {
        height: 10rem;
      }
    `,
  ];

  disconnectedCallback(): void {
    this.generation++;
    this.open = false;
    super.disconnectedCallback();
  }

  private get dirty(): boolean {
    return this.saved !== undefined && this.draft !== this.saved;
  }

  private show(): void {
    this.open = true;
    void this.load();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    const reader = getConsoleReaderIdentity();
    this.saved = undefined;
    this.saving = false;
    this.failure = '';
    this.status = '';
    try {
      const { note, max_length } = await getConnectionNote();
      if (generation !== this.generation) return;
      if (reader !== getConsoleReaderIdentity()) throw Error();
      this.saved = this.draft = note;
      this.limit = max_length;
      await this.updateComplete;
      this.field?.focus();
    } catch {
      if (generation === this.generation)
        this.failure = 'Could not load the note.';
    }
  }

  private async save(): Promise<void> {
    if (this.saving || !this.dirty) return;
    const generation = this.generation;
    this.saving = true;
    this.failure = '';
    this.status = '';
    try {
      const { note } = await updateConnectionNote(this.draft);
      if (generation !== this.generation) return;
      this.saved = this.draft = note;
      this.status = note
        ? 'Saved. Agents get it when they next connect.'
        : 'Note removed.';
    } catch {
      if (generation === this.generation)
        this.failure = 'Could not save the note. Try again.';
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }

  /** A stray click outside must not throw away an unsaved note. */
  private keepDraft(event: CustomEvent<{ source: string }>): void {
    if (event.detail.source === 'overlay' && (this.dirty || this.saving))
      event.preventDefault();
  }

  private closed(event: Event): void {
    if (event.target !== event.currentTarget) return;
    this.generation++;
    this.open = false;
  }

  private editor(): unknown {
    if (this.saved === undefined)
      return this.failure
        ? html`<p role="alert">
            ${this.failure}
            <sl-button size="small" @click=${() => void this.load()}
              >Retry</sl-button
            >
          </p>`
        : html`<sl-skeleton
            effect="none"
            role="status"
            aria-label="Loading"
          ></sl-skeleton>`;
    return html`<sl-textarea
        label="Note"
        rows="7"
        maxlength=${this.limit}
        ?disabled=${this.saving}
        .value=${this.draft}
        @sl-input=${(event: Event) => {
          this.draft = (event.target as SlTextarea).value;
          this.status = '';
        }}
      ></sl-textarea>
      <p class="help count">
        ${count(this.draft.length)} of ${count(this.limit)} characters
      </p>
      <p class="help">
        Example: For meeting notes, check both Recorder and Archive. They are
        behind the Hub server, so search for its tools first.
      </p>
      <p class="help">
        Agents pick up a change when they reconnect. Everyone who connects can
        read this note, so do not put secrets in it.
      </p>
      ${this.failure ? html`<p class="help" role="alert">${this.failure}</p>` : nothing}
      <p class="help" role="status">${this.status}</p>`;
  }

  render(): unknown {
    return html`<sl-button size="small" @click=${this.show}
        >Note for agents</sl-button
      >
      <sl-dialog
        label="Note for agents"
        data-console-form
        ?open=${this.open}
        @sl-request-close=${this.keepDraft}
        @sl-after-hide=${this.closed}
      >
        ${
          this.open
            ? html`<p>
                  Tell agents which tools to use for which task. Every MCP
                  client gets this note when it connects to this account.
                </p>
                ${this.editor()}`
            : nothing
        }
        <sl-button
          slot="footer"
          ?disabled=${this.saving}
          @click=${() => this.renderRoot.querySelector('sl-dialog')?.hide()}
          >${this.dirty ? 'Cancel' : 'Done'}</sl-button
        >
        <sl-button
          slot="footer"
          variant="primary"
          ?loading=${this.saving}
          ?disabled=${!this.dirty}
          @click=${() => void this.save()}
          >Save note</sl-button
        >
      </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'connection-note': ConnectionNote;
  }
}
