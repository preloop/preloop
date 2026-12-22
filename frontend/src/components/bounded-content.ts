import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

export interface HiddenLinesDetail {
  /** Lines below the cut, estimated from what is laid out. 0 when none. */
  lines: number;
}

/** "About 1,200 more lines are hidden", the one wording for a cut. */
export function hiddenLinesText(lines: number): string {
  return lines === 1
    ? 'About 1 more line is hidden'
    : `About ${lines.toLocaleString('en-US')} more lines are hidden`;
}

/**
 * Content that may be long, cut at one height and never silently.
 *
 * The children render in full and this element clips them, so there is one
 * cut and one count however many parts the content has. The count is measured
 * from the layout, which is the only place a wrapped line has a length, and is
 * reported through `hidden-lines` so a decision can state it.
 */
@customElement('bounded-content')
export class BoundedContent extends LitElement {
  @property({ type: Boolean, reflect: true }) open = false;
  @state() private lines = 0;
  private observer?: ResizeObserver;

  static styles = css`
    :host {
      display: block;
      min-width: 0;
    }
    /* clip, not hidden: nothing can scroll the cut part half into view. */
    .box {
      max-height: var(--bounded-content-height, min(56vh, 34rem));
      overflow: clip;
    }
    :host([open]) .box {
      max-height: none;
      overflow: visible;
    }
    .more {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      border-top: 1px solid var(--console-hairline);
      padding-top: var(--sl-spacing-x-small);
      color: var(--sl-color-neutral-800);
      font-size: var(--console-text-meta);
    }
    button {
      font: inherit;
      background: none;
      border: 0;
      padding: 0;
      min-height: 32px;
      color: var(--console-link-color);
      cursor: pointer;
    }
    button:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: var(--sl-focus-ring-offset);
    }
    @media (max-width: 767px), (pointer: coarse) {
      button {
        min-height: 44px;
      }
    }
    @media print {
      .box {
        max-height: none;
        overflow: visible;
      }
      .more {
        display: none;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated) this.observe();
  }

  disconnectedCallback(): void {
    this.observer?.disconnect();
    this.observer = undefined;
    super.disconnectedCallback();
  }

  protected firstUpdated(): void {
    this.observe();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (changed.has('open')) this.measure();
  }

  private observe(): void {
    if (typeof ResizeObserver === 'undefined') return;
    this.observer?.disconnect();
    // Next frame: drawing the notice inside the callback would resize the box
    // it is reporting on.
    this.observer = new ResizeObserver(() =>
      requestAnimationFrame(() => {
        if (this.isConnected) this.measure();
      })
    );
    for (const node of this.renderRoot.querySelectorAll('.box, .inner'))
      this.observer.observe(node);
  }

  private measure(): void {
    const box = this.renderRoot.querySelector<HTMLElement>('.box');
    const inner = this.renderRoot.querySelector<HTMLElement>('.inner');
    if (!box || !inner) return;
    const over = this.open ? 0 : inner.offsetHeight - box.clientHeight;
    const lineHeight = parseFloat(getComputedStyle(inner).lineHeight) || 20;
    const lines = over > 4 ? Math.max(1, Math.round(over / lineHeight)) : 0;
    if (lines === this.lines) return;
    this.lines = lines;
    this.dispatchEvent(
      new CustomEvent<HiddenLinesDetail>('hidden-lines', {
        detail: { lines },
        bubbles: true,
        composed: true,
      })
    );
  }

  /** Focus must never land on something the cut hides. */
  private onFocus(event: FocusEvent): void {
    const box = this.renderRoot.querySelector<HTMLElement>('.box');
    const target = event.composedPath()[0];
    if (this.open || !this.lines || !box || !(target instanceof HTMLElement))
      return;
    if (
      target.getBoundingClientRect().bottom > box.getBoundingClientRect().bottom
    )
      this.open = true;
  }

  render() {
    return html`<div class="box" @focusin=${this.onFocus}>
        <div class="inner"><slot></slot></div>
      </div>
      ${
        this.lines
          ? html`<div class="more">
              <span>${hiddenLinesText(this.lines)}.</span>
              <button type="button" @click=${() => (this.open = true)}>
                Show everything
              </button>
            </div>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'bounded-content': BoundedContent;
  }
}
