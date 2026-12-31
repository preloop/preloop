import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { unsafeHTML } from 'lit/directives/unsafe-html.js';
import {
  markdownBodyCss,
  renderUntrustedMarkdownChecked,
} from '../utils/markdown';
import { visibleText } from '../utils/visible-text';

/** A read-only view. A replacement value always gets its own safety check. */
@customElement('approval-prose')
export class ApprovalProse extends LitElement {
  @property() source = '';
  @state() private showSource = false;
  private preview = { html: '', omitted: 0 };

  static styles = css`
    ${unsafeCSS(markdownBodyCss)}
    :host {
      display: block;
      min-width: 0;
      white-space: normal;
      overflow-wrap: anywhere;
    }
    button {
      font: inherit;
      font-size: var(--sl-font-size-small);
      background: none;
      color: var(--sl-color-primary-700);
      cursor: pointer;
      border: none;
      text-decoration: underline;
      padding: 0 0 var(--sl-spacing-x-small);
    }
    .markdown-body {
      overflow-wrap: anywhere;
      overflow-x: auto;
    }
    .markdown-body p,
    pre {
      white-space: pre-wrap;
    }
    pre {
      margin: 0;
      font-size: var(--sl-font-size-small);
    }
    .warning {
      color: var(--sl-color-warning-800);
      margin: 0 0 var(--sl-spacing-small);
    }
  `;

  protected willUpdate(changes: PropertyValues<this>): void {
    if (!changes.has('source')) return;
    this.preview = renderUntrustedMarkdownChecked(
      visibleText(this.source),
      true
    );
    this.showSource = this.preview.omitted > 0;
  }

  render(): unknown {
    return html`
      ${this.preview.omitted ? html`<p class="warning">Preview omits content. Read the source before approving.</p>` : nothing}
      <button
        type="button"
        @click=${() => (this.showSource = !this.showSource)}
      >
        ${this.showSource ? 'Preview' : 'Source'}
      </button>
      ${
        this.showSource
          ? html`<pre>${visibleText(this.source)}</pre>`
          : html`<div class="markdown-body">
              ${unsafeHTML(this.preview.html)}
            </div>`
      }
    `;
  }
}
