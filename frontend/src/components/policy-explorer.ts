import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { readArgument } from '../utils/argument-tokens';
import { policyOutline, type Row, type Section } from '../utils/policy-outline';

const pageSize = 100;
type Item = { row: Row; depth: number };

/** A bounded page keeps every visible disclosure and rule link tabbable. */
@customElement('policy-explorer')
export class PolicyExplorer extends LitElement {
  @property() text = '';
  @property({ attribute: false }) ruleIds?: string[][];
  @state() private query = '';
  @state() private page = 0;
  @state() private message = '';
  private outline = policyOutline('', []);
  private expanded = new Set<Section>();
  private visible: Item[] = [];
  private current = -1;
  private hits = new Set<number>();

  protected willUpdate(changes: PropertyValues<this>): void {
    if (changes.has('text') || changes.has('ruleIds')) {
      this.outline = policyOutline(this.text, this.ruleIds ?? []);
      this.expanded = new Set(
        this.outline.sections.filter((s) => s.name === 'tools')
      );
      this.search(this.query);
      this.message = '';
    }
  }

  private search(value: string): void {
    this.query = value;
    this.hits.clear();
    this.page = 0;
    if (value) {
      const term = value.toLowerCase();
      this.outline.lines.forEach((line, i) => {
        if (line.toLowerCase().includes(term)) this.hits.add(i);
      });
    }
    this.refresh(true);
  }

  private refresh(reveal = false): void {
    const visible: Item[] = [];
    // Search the original lines. Keep context in each matching leaf, and
    // skip whole branches with no matches, even when they were open.
    const visit = (rows: Row[], depth: number): boolean => {
      let matched = false;
      for (const row of rows) {
        if (typeof row === 'number') {
          const hit = this.hits.has(row);
          if (!this.query || depth || hit) visible.push({ row, depth });
          matched ||= hit;
          continue;
        }
        const start = visible.length;
        visible.push({ row, depth });
        if (!this.query && !this.expanded.has(row)) continue;
        const found = visit(row.children, depth + 1);
        matched ||= found;
        if (this.query && !found) visible.length = start;
        else if (reveal && this.query) this.expanded.add(row);
        else if (!this.expanded.has(row)) visible.length = start + 1;
      }
      return matched;
    };
    visit(this.outline.roots, 0);
    this.visible = visible;
    this.current = -1;
    this.page = Math.min(this.page, this.pages - 1);
    this.requestUpdate();
    if (reveal && this.query && this.hits.size) this.jump(1, -1);
  }

  private get pages(): number {
    return Math.max(1, Math.ceil(this.visible.length / pageSize));
  }

  private jump(direction: number, from: number): void {
    if (!this.hits.size) return;
    if (
      this.current < 0 &&
      !this.visible.some(
        (item) => typeof item.row === 'number' && this.hits.has(item.row)
      )
    ) {
      this.refresh(true);
      return;
    }
    const length = this.visible.length;
    if (from < 0 && direction < 0) from = 0;
    for (let n = 1; n <= length; n++) {
      const i = (from + direction * n + length) % length;
      const line = this.visible[i].row;
      if (typeof line !== 'number' || !this.hits.has(line)) continue;
      this.page = Math.floor(i / pageSize);
      this.current = i;
      this.requestUpdate();
      void this.updateComplete.then(() => {
        const hit = this.renderRoot.querySelector<HTMLElement>('.current');
        if (hit) {
          const controls = this.renderRoot.querySelector('header')!;
          hit.style.scrollMarginTop = controls.clientHeight + 'px';
          hit.scrollIntoView({ block: 'nearest' });
        }
      });
      return;
    }
  }

  private changePage(step: number): void {
    this.page += step;
    this.current = -1;
    this.scrollIntoView({ block: 'start' });
  }

  private all(open: boolean): void {
    this.expanded = new Set(open ? this.outline.sections : []);
    this.page = 0;
    this.refresh();
  }

  private async copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(this.text);
      this.message = 'File copied.';
    } catch {
      this.message = 'Could not copy. Download the file instead.';
    }
  }

  private line(index: number, current: boolean): unknown {
    const text = this.outline.lines[index];
    const id = this.outline.links.get(index);
    const match = this.hits.has(index);
    return html`<div
      class="line ${match ? 'match' : ''} ${current && match ? 'current' : ''}"
    >
      <span class="number"><span class="sr">Line </span>${index + 1}</span>
      <code
        >${readArgument(text, 'yaml', true).lines[0].map((piece) => html`<span class=${piece.tone ?? ''}>${piece.text}</span>`)}</code
      >
      ${id ? html`<a aria-label=${'Open rule on line ' + (index + 1)} href=${'/console/rules/edit?rule=' + encodeURIComponent(id)}>Open rule</a>` : nothing}
    </div>`;
  }

  private heading(section: Section, depth: number): unknown {
    const open = this.expanded.has(section);
    return html`<div
      class="group"
      style=${'padding-inline-start:' + depth + 'rem'}
    >
      <div role="heading" aria-level=${2 + depth}>
        <button
          aria-expanded=${String(open)}
          @click=${() => {
            if (open) this.expanded.delete(section);
            else this.expanded.add(section);
            this.refresh();
          }}
        >
          <span aria-hidden="true">${open ? '▾' : '▸'}</span>
          <strong>${section.name}</strong>
          <span class="count">${section.count}</span>
        </button>
      </div>
      ${section.description ? html`<p>${section.description}</p>` : nothing}
    </div>`;
  }

  protected render(): unknown {
    const start = this.page * pageSize;
    const matchCount = this.hits.size;
    const active = this.visible[this.current]?.row;
    return html`<header>
        <div class="toolbar">
          <input
            type="search"
            aria-label="Search policy file"
            placeholder="Search in file"
            .value=${this.query}
            @input=${(e: Event) => this.search((e.target as HTMLInputElement).value)}
            @keydown=${(e: KeyboardEvent) => {
              if (e.key === 'Enter')
                this.jump(e.shiftKey ? -1 : 1, this.current);
            }}
          />
          <button @click=${() => this.all(false)}>Collapse all</button>
          <button @click=${() => this.all(true)}>Expand all</button>
          <button @click=${this.copy}>Copy</button>
          <button @click=${() => this.dispatchEvent(new Event('download'))}>
            Download
          </button>
        </div>
        <div class="summary">
          <span role="status"
            >${this.query ? (matchCount ? matchCount.toLocaleString() + (matchCount === 1 ? ' matching line' : ' matching lines') : 'No matches') : this.outline.lines.length.toLocaleString() + ' lines'}${typeof active === 'number' ? ' · Line ' + (active + 1) : nothing}
            · Credentials are masked. ${this.message}</span
          >
          ${matchCount > 1 ? html`<button @click=${() => this.jump(-1, this.current)}>Previous match</button><button @click=${() => this.jump(1, this.current)}>Next match</button>` : nothing}
          ${
            this.pages > 1
              ? html`<nav aria-label="File pages">
                  <button
                    ?disabled=${!this.page}
                    @click=${() => this.changePage(-1)}
                  >
                    Previous
                  </button>
                  <span aria-live="polite"
                    >Page ${this.page + 1} of ${this.pages}</span
                  >
                  <button
                    ?disabled=${this.page + 1 === this.pages}
                    @click=${() => this.changePage(1)}
                  >
                    Next
                  </button>
                </nav>`
              : nothing
          }
        </div>
      </header>
      <section aria-label="Policy contents">
        ${repeat(
          this.visible.slice(start, start + pageSize),
          (item) => item.row,
          ({ row, depth }, i) =>
            typeof row === 'number'
              ? this.line(row, this.current === start + i)
              : this.heading(row, depth)
        )}
      </section>`;
  }

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      color: var(--console-body-color);
      font-size: var(--console-text-body, 0.9375rem);
    }
    header {
      background: var(--console-page);
      padding-top: var(--sl-spacing-x-small);
    }
    @media (min-height: 660px) {
      header {
        position: sticky;
        top: 0;
        z-index: 1;
      }
    }
    .toolbar,
    .summary,
    nav,
    button {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    input,
    button {
      box-sizing: border-box;
      font: inherit;
      color: inherit;
      min-height: 44px;
      background: var(--console-button-face);
      border: 1px solid var(--console-button-border);
      border-radius: var(--sl-border-radius-medium);
      padding: 0 var(--sl-spacing-small);
    }
    input {
      flex: 1 1 16rem;
      min-width: 0;
      max-width: 100%;
      background: var(--console-surface);
    }
    input::placeholder,
    .count,
    .summary,
    p,
    .number,
    .hljs-comment {
      color: var(--console-help-color);
    }
    button {
      cursor: pointer;
      justify-content: center;
    }
    .group button,
    a {
      scroll-margin-top: 12rem;
    }
    button:hover {
      background: var(--console-hover-tint);
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
    :focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: 2px;
    }
    .summary {
      justify-content: space-between;
      padding-block: var(--sl-spacing-small);
      font-size: var(--console-text-meta, 0.875rem);
    }
    section {
      border-radius: var(--sl-border-radius-large);
      background: var(--console-surface);
      border: var(--console-card-border);
      overflow-wrap: anywhere;
      padding: var(--sl-spacing-small);
    }
    .group {
      border-top: 1px solid var(--console-hairline);
    }
    .group:first-child {
      border: 0;
    }
    .group button {
      width: 100%;
      border: 0;
      background: transparent;
      justify-content: start;
      text-align: start;
    }
    .group button:hover {
      background: var(--console-hover-tint);
    }
    strong {
      font-family: var(--sl-font-mono);
      min-width: 0;
    }
    p {
      margin: 0 0 0.75rem 1.8rem;
      line-height: 1.45;
    }
    .count {
      margin-inline-start: auto;
      font-size: var(--console-text-meta, 0.875rem);
    }
    .line {
      display: flex;
      gap: 0.625rem;
      align-items: baseline;
      font: var(--console-text-meta, 0.875rem)/1.7 var(--sl-font-mono);
      padding-block: 2px;
    }
    .number {
      min-width: 5ch;
      text-align: end;
      user-select: none;
    }
    code {
      font: inherit;
      white-space: pre-wrap;
      min-width: 0;
      flex: 1;
    }
    a {
      color: var(--console-link-color);
      font-family: var(--sl-font-sans);
      min-height: 24px;
    }
    .hljs-attr {
      color: var(--console-link-color);
      font-weight: 600;
    }
    .hljs-string {
      color: var(--sl-color-success-800);
    }
    .hljs-literal,
    .hljs-number {
      color: var(--sl-color-warning-800);
    }
    .match {
      background: var(--console-selected-tint);
    }
    .current {
      box-shadow: inset 3px 0 var(--console-action);
    }
    .sr {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
    }
    @media (max-width: 600px) {
      input {
        flex-basis: 100%;
      }
      .group button,
      a {
        scroll-margin-top: 23rem;
      }
      .summary,
      nav {
        gap: 0.375rem;
      }
      .toolbar button {
        flex: 1 1 40%;
      }
      .line {
        flex-wrap: wrap;
        row-gap: 0;
      }
      a {
        flex-basis: 100%;
        padding-inline-start: 6ch;
        min-height: 36px;
      }
    }
  `;
}
