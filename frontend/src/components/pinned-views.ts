import { css, html, LitElement, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, state } from 'lit/decorators.js';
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
 */
@customElement('pinned-views')
export class PinnedViews extends LitElement {
  @state() private pins: PinnedView[] = [];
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
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      header {
        display: flex;
        justify-content: space-between;
        align-items: baseline;
        gap: var(--sl-spacing-small);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .count,
      .summary,
      .empty {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        display: flex;
        justify-content: space-between;
        align-items: start;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-small) 0;
      }
      li + li {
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
      button {
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        font-size: var(--console-text-meta);
        color: var(--console-link-color);
        cursor: pointer;
        flex: none;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(PINS_CHANGED_EVENT, this.refresh);
    this.unbind = currentConsoleSession()?.cache.onDispose(() => {
      this.pins = [];
    });
    this.refresh();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener(PINS_CHANGED_EVENT, this.refresh);
    this.unbind?.();
  }

  render(): unknown {
    return html`<section aria-labelledby="pinned">
      <header>
        <h2 id="pinned">Pinned views</h2>
        <span class="count">${this.pins.length} saved</span>
      </header>
      ${
        this.pins.length
          ? html`<ul>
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
            </ul>`
          : html`<p class="empty">
              Use Pin view on a filtered list to keep it here.
            </p>`
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'pinned-views': PinnedViews;
  }
}
