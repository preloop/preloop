import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import {
  pinSummary,
  PINS_CHANGED_EVENT,
  readPins,
  unpinView,
  type PinnedView,
} from '../console-pins';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';

/**
 * Pinned views on Home: the person's saved shortcuts to filtered lists, each
 * with its name and the filters it restores. Opening a pin reads the list
 * fresh; Unpin removes only the shortcut.
 *
 * With no pins the element renders nothing and sets `hidden`, so Home keeps
 * no column, heading or gap for it: pin discovery stays on the filtered
 * lists. Beside the sections (`beside`) the list is always open; below them
 * it is one compact disclosure row that starts closed.
 */
@customElement('pinned-views')
export class PinnedViews extends LitElement {
  /** Home places this beside the sections, where the list stays open. */
  @property({ type: Boolean, reflect: true }) beside = false;
  @state() private pins: PinnedView[] = [];
  @state() private expanded = false;
  private unbind?: () => void;
  private readonly refresh = (): void => {
    this.pins = readPins();
  };

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      :host([hidden]) {
        display: none;
      }
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
      }
      header {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 2.25rem;
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
        flex: 1;
        min-width: 0;
      }
      h2 button {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        width: 100%;
        min-height: 2.25rem;
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        color: inherit;
        text-align: start;
        cursor: pointer;
      }
      h2 button:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
        border-radius: var(--sl-border-radius-small);
      }
      .chevron {
        margin-inline-start: auto;
        color: var(--console-meta-color);
        transition: transform var(--sl-transition-fast, 150ms);
      }
      [aria-expanded='true'] .chevron {
        transform: rotate(90deg);
      }
      .count,
      .summary {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        font-weight: 400;
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      ul[hidden] {
        display: none;
      }
      li {
        display: flex;
        justify-content: space-between;
        align-items: start;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
        border-top: 1px solid var(--console-hairline);
      }
      li > div {
        min-width: 0;
      }
      a {
        color: var(--console-link-color);
        overflow-wrap: anywhere;
      }
      .summary {
        margin-top: 2px;
      }
      li button {
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        font-size: var(--console-text-meta);
        color: var(--console-link-color);
        cursor: pointer;
        flex: none;
        min-height: 1.5rem;
      }
      /* Below the sections the open list reads in columns, not one long
         narrow strip. */
      :host(:not([beside])) ul:not([hidden]) {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(16rem, 1fr));
        column-gap: var(--sl-spacing-large);
      }
      @media (max-width: 767px) {
        section {
          padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        }
        li button {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(PINS_CHANGED_EVENT, this.refresh);
    this.unbind = currentConsoleSession()?.cache.onDispose(() => {
      this.pins = [];
      this.expanded = false;
    });
    this.refresh();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener(PINS_CHANGED_EVENT, this.refresh);
    this.unbind?.();
  }

  protected willUpdate(): void {
    // Nothing saved: no heading, card or gap on Home. The last Unpin hands
    // the width straight back to the sections.
    this.hidden = this.pins.length === 0;
  }

  render(): unknown {
    if (!this.pins.length) return nothing;
    const open = this.beside || this.expanded;
    const count = html`<span class="count">${this.pins.length} saved</span>`;
    return html`<section aria-labelledby="pinned">
      <header>
        ${
          this.beside
            ? html`<h2 id="pinned">Pinned views</h2>
                ${count}`
            : html`<h2>
                <button
                  id="pinned"
                  type="button"
                  aria-expanded=${open ? 'true' : 'false'}
                  aria-controls="pins"
                  @click=${() => (this.expanded = !this.expanded)}
                >
                  Pinned views ${count}
                  <span class="chevron" aria-hidden="true">›</span>
                </button>
              </h2>`
        }
      </header>
      <ul id="pins" ?hidden=${!open}>
        ${repeat(
          this.pins,
          (pin) => pin.id,
          (pin) =>
            html`<li data-id=${pin.id}>
              <div>
                <a href=${pin.href}>${pin.name}</a>
                <div class="summary">${pinSummary(pin)}</div>
              </div>
              <button
                aria-label=${`Unpin ${pin.name}`}
                @click=${() => unpinView(pin.id)}
              >
                Unpin
              </button>
            </li>`
        )}
      </ul>
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'pinned-views': PinnedViews;
  }
}
