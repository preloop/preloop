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
  @property({ type: Number }) limit = 0;
  @state() private expanded = false;
  private excerpt = '';
  private excerptHtml = '';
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
    if (!changes.has('source') && !changes.has('limit')) return;
    this.expanded = false;
    this.excerpt = '';
    // Check the whole argument, including anything beyond the excerpt.
    this.preview = renderUntrustedMarkdownChecked(
      visibleText(this.source),
      true
    );
    this.showSource = this.preview.omitted > 0;
    if (this.limit && this.source.length > this.limit) {
      const prefix = Array.from(this.source).slice(0, this.limit).join('');
      if (prefix === this.source) return;
      this.excerpt = visibleText(prefix) + '…';
      const checked = renderUntrustedMarkdownChecked(this.excerpt, true);
      this.excerptHtml = checked.html;
      if (checked.omitted) this.showSource = true;
    }
  }

  render(): unknown {
    const short = this.excerpt && !this.expanded;
    return html`
      ${
        this.excerpt
          ? html`<button
              type="button"
              aria-expanded=${String(this.expanded)}
              @click=${() => (this.expanded = !this.expanded)}
            >
              ${this.expanded ? 'Show less' : 'Show full content'}
            </button>`
          : nothing
      }
      ${
        this.preview.omitted
          ? html`<p class="warning">
              Preview omits content. Read the source before approving.
            </p>`
          : nothing
      }
      <button
        type="button"
        @click=${() => (this.showSource = !this.showSource)}
      >
        ${this.showSource ? 'Preview' : 'Source'}
      </button>
      ${
        this.showSource
          ? html`<pre>${short ? this.excerpt : visibleText(this.source)}</pre>`
          : html`<div class="markdown-body">
              ${unsafeHTML(short ? this.excerptHtml : this.preview.html)}
            </div>`
      }
    `;
  }
}
