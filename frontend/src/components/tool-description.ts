import { consoleDialogMotion } from '../console-transition';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import { unsafeHTML } from 'lit/directives/unsafe-html.js';
import { markdownBodyCss, renderToolMarkdown } from '../utils/markdown';
import { highlightParts } from '../utils/tools-organisation';

@customElement('tool-description')
export class ToolDescription extends LitElement {
  @property() description = '';
  @property() highlight = '';
  @property() toolName = '';
  @state() private clipped = false;
  @state() private open = false;
  @query('.preview') private preview!: HTMLElement;
  @query('dialog') private dialog!: HTMLDialogElement;

  private observer = new ResizeObserver(() => this.measure());

  static styles = [
    unsafeCSS(markdownBodyCss),
    consoleDialogMotion,
    css`
      :host {
        display: block;
        min-width: 0;
      }
      .line {
        display: flex;
        align-items: baseline;
        gap: 0.5em;
      }
      .preview {
        overflow: hidden;
        white-space: nowrap;
        text-overflow: ellipsis;
      }
      button {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: 0;
        padding: 0;
        cursor: pointer;
        white-space: nowrap;
      }
      button:hover {
        text-decoration: underline;
      }
      mark {
        background: var(--sl-color-warning-200);
        color: inherit;
      }
      dialog {
        color: var(--sl-color-neutral-900);
        background: var(--console-surface, var(--sl-panel-background-color));
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 1rem;
        width: min(68ch, 84vw);
        white-space: normal;
        font: 14px/1.5 var(--sl-font-sans);
      }
      dialog::backdrop {
        background: rgb(0 0 0 / 45%);
      }
      header {
        display: flex;
        justify-content: space-between;
        gap: 1rem;
        margin-bottom: 0.75rem;
      }
      .markdown-body {
        max-height: 60dvh;
        overflow: auto;
        overflow-wrap: anywhere;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.observer.observe(this);
  }

  disconnectedCallback(): void {
    this.observer.disconnect();
    super.disconnectedCallback();
  }

  private measure(): void {
    if (this.preview) {
      // Include the space the disclosure occupies when deciding if it is needed.
      this.clipped = this.preview.scrollWidth > this.clientWidth;
    }
  }

  protected updated(changes: Map<PropertyKey, unknown>): void {
    if (changes.has('description')) {
      this.measure();
      if (this.dialog?.open) this.dialog.close();
    }
  }

  protected render() {
    const text = (this.description || '').trim();
    if (!text) return nothing;
    const first = text.split(/\r?\n/, 1)[0].split(/(?<=[.!?])\s+/, 1)[0];
    const more = first !== text || this.clipped;
    return html`<div class="line">
        <span class="preview"
          >${highlightParts(first, this.highlight).map((part) =>
            part.match ? html`<mark>${part.text}</mark>` : part.text
          )}</span
        >${
          more
            ? html`<button
                type="button"
                aria-haspopup="dialog"
                aria-label=${`Show more about ${this.toolName || 'this tool'}`}
                @click=${(event: Event) => {
                  event.stopPropagation();
                  this.open = true;
                  this.dialog.showModal();
                }}
              >
                Show more
              </button>`
            : nothing
        }
      </div>
      ${
        more
          ? html`<dialog
              aria-labelledby="heading"
              @click=${(event: Event) => event.stopPropagation()}
              @close=${() => {
                this.open = false;
              }}
            >
              <header>
                <strong id="heading"
                  >${this.toolName || 'Tool'} description</strong
                >
                <button type="button" @click=${() => this.dialog.close()}>
                  Close
                </button>
              </header>
              <div class="markdown-body" tabindex="0">
                ${this.open ? unsafeHTML(renderToolMarkdown(text)) : nothing}
              </div>
            </dialog>`
          : nothing
      }`;
  }
}
