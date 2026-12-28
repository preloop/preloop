import { visibleText } from '../utils/visible-text';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  argumentLanguage,
  languages,
  type Language,
} from '../utils/argument-language';
import type { Reading, Piece } from '../utils/argument-tokens';

@customElement('approval-code')
export class ApprovalCode extends LitElement {
  @property({ attribute: false }) source = '';
  @property() language: Language = 'text';
  /** Open embedded files and drop the scroll box: the host bounds it. */
  @property({ type: Boolean, reflect: true }) full = false;
  @state() private reading?: Reading;
  @state() private raw = false;
  @state() private wrap = true;
  @state() private copied = '';
  @state() private expanded = new Set<Piece>();
  private revision = 0;

  protected willUpdate(changes: PropertyValues): void {
    if (changes.has('source') || changes.has('language')) {
      this.raw = false;
      this.copied = '';
      void this.read();
    }
  }

  /** A Windows line end is a line end here, not a hidden character. */
  private get lines(): string {
    return this.source.replace(/\r\n/g, '\n');
  }

  private async read(): Promise<void> {
    const revision = ++this.revision;
    this.expanded = new Set();
    this.reading = undefined;
    try {
      const { readArgument } = await import('../utils/argument-tokens');
      if (revision === this.revision)
        this.reading = readArgument(this.lines, this.language, this.raw);
    } catch {
      if (revision === this.revision)
        this.reading = {
          folded: false,
          formatted: false,
          lines: this.lines.split('\n').map((text) => [{ text }]),
        };
    }
    if (this.full && revision === this.revision)
      this.expanded = new Set(
        this.reading?.lines.flat().filter((piece) => piece.file !== undefined)
      );
  }

  private async copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(this.source);
      this.copied = 'Copied';
    } catch {
      this.copied = 'Copy failed';
    }
  }

  private renderPiece(piece: Piece) {
    const file = piece.file;
    if (file === undefined)
      return piece.tone
        ? html`<span class=${piece.tone}>${visibleText(piece.text)}</span>`
        : visibleText(piece.text);
    const language = argumentLanguage(file);
    const lines = file.split(/\r\n?|\n/).length;
    return html`<details
      ?open=${this.expanded.has(piece)}
      @toggle=${(event: Event) => {
        const next = new Set(this.expanded);
        if ((event.currentTarget as HTMLDetailsElement).open) next.add(piece);
        else next.delete(piece);
        this.expanded = next;
      }}
    >
      <summary>Embedded file, ${lines} lines, ${languages[language]}</summary>
      ${this.expanded.has(piece) ? html`<approval-code ?full=${this.full} .source=${file} .language=${language}></approval-code>` : nothing}
    </details>`;
  }

  render() {
    const view = this.reading;
    return html`<div class="toolbar">
        <span
          >${languages[this.language]} ·
          ${Array.from(this.source).length.toLocaleString('en-US')}
          characters${view?.formatted ? ' · formatted for reading' : ''}</span
        >
        ${
          this.raw || view?.formatted || view?.folded
            ? html`<button
                data-raw
                @click=${() => {
                  this.raw = !this.raw;
                  void this.read();
                }}
              >
                ${this.raw ? 'Reading view' : 'Raw text'}
              </button>`
            : nothing
        }
        <button
          data-wrap
          aria-pressed=${this.wrap}
          @click=${() => (this.wrap = !this.wrap)}
        >
          Wrap
        </button>
        <button data-copy @click=${this.copy}>
          ${this.copied || 'Copy original'}
        </button>
      </div>
      <div
        tabindex="0"
        role="region"
        aria-label="Argument"
        class=${this.wrap ? 'lines wrap' : 'lines'}
      >
        ${view ? view.lines.map((line, i) => html`<div class="line"><span aria-hidden="true" class="number">${i + 1}</span><code>${line.map((piece) => this.renderPiece(piece))}</code></div>`) : html`<pre>${visibleText(this.source)}</pre>`}
      </div>`;
  }

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      max-width: 100%;
      white-space: normal;
      font-size: var(--console-text-meta);
      color: var(--sl-color-neutral-900);
    }
    .toolbar {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
      color: var(--console-meta-color);
    }
    .toolbar span {
      margin-right: auto;
    }
    button,
    summary {
      font: inherit;
      color: var(--console-link-color);
      cursor: pointer;
    }
    button {
      padding: var(--sl-spacing-x-small);
      border: none;
      background: none;
      min-height: 32px;
    }
    button[aria-pressed='true'] {
      text-decoration: underline;
      text-underline-offset: 4px;
    }
    .lines {
      background: var(--console-page);
      overflow: auto;
      max-height: 55vh;
      line-height: 1.55;
      padding-block: var(--sl-spacing-small);
      font-family: var(--sl-font-mono);
    }
    :host([full]) .lines {
      max-height: none;
    }
    .line {
      display: flex;
    }
    .lines:not(.wrap) .line {
      min-width: max-content;
    }
    .number {
      min-width: 4ch;
      flex: none;
      text-align: right;
      padding-inline: var(--sl-spacing-small);
      user-select: none;
      color: var(--sl-color-neutral-600);
      font-variant-numeric: tabular-nums;
    }
    code,
    pre {
      font: inherit;
      white-space: pre;
    }
    .wrap code,
    .wrap pre {
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      min-width: 0;
    }
    details {
      display: inline-block;
      max-width: 100%;
      white-space: normal;
      vertical-align: top;
    }
    details[open] {
      display: block;
      max-width: min(100%, 75vw);
      border-inline-start: 2px solid var(--console-hairline);
      padding-left: var(--sl-spacing-small);
    }
    summary {
      font-weight: 600;
    }
    .hljs-keyword,
    .hljs-attr,
    .hljs-attribute,
    .hljs-meta,
    .hljs-built_in {
      color: var(--sl-color-primary-700);
      font-weight: 600;
    }
    .hljs-string,
    .hljs-regexp {
      color: var(--sl-color-success-800);
    }
    .hljs-number,
    .hljs-literal,
    .hljs-type,
    .hljs-title,
    .hljs-variable {
      color: var(--sl-color-warning-800);
    }
    .hljs-comment {
      color: var(--sl-color-neutral-600);
    }
    @media (pointer: coarse) {
      button,
      summary {
        min-height: 44px;
      }
    }
    @media (prefers-reduced-motion: reduce) {
      * {
        transition: none;
        animation: none;
      }
    }
  `;
}
