import { LOCATION_CHANGED } from '../router';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import {
  returningPin,
  watchPins,
  readPins,
  openPin,
  savePin,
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
  private request?: AbortController;
  @state() private busy = false;
  @state() private error = '';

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
      .open {
        flex: 1;
        min-width: 0;
        text-align: start;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body);
      }
      .open span {
        display: block;
      }
      .open:hover .name,
      .remove:hover {
        text-decoration: underline;
      }
      li button:focus-visible {
        outline: 2px solid currentColor;
        outline-offset: 2px;
      }
      @media (prefers-reduced-motion: reduce) {
        .chevron {
          transition: none;
        }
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
        grid-template-columns: repeat(auto-fill, minmax(min(16rem, 100%), 1fr));
        column-gap: var(--sl-spacing-large);
      }
      @media (max-width: 767px) {
        section {
          padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        li button,
        h2 button {
          min-width: 44px;
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(LOCATION_CHANGED, this.restoreOnBack);
    this.unbind = watchPins(() => {
      const index = this.focusIndex();
      this.pins = readPins();
      if (!this.restoreOnBack() && index >= 0 && !this.busy)
        void this.restore(index);
    });
  }

  private restoreOnBack = (): boolean => {
    const target = returningPin();
    const back = this.pins.findIndex((pin) => pin.id === target);
    if (back < 0) return false;
    this.expanded = true;
    void this.restore(back, true);
    return true;
  };

  disconnectedCallback(): void {
    window.removeEventListener(LOCATION_CHANGED, this.restoreOnBack);
    this.request?.abort();
    this.unbind?.();
    super.disconnectedCallback();
  }

  private focusIndex(): number {
    const row = this.shadowRoot?.activeElement?.closest('li');
    return row ? [...this.renderRoot.querySelectorAll('li')].indexOf(row) : -1;
  }
  private async restore(index: number, back = false): Promise<void> {
    await this.updateComplete;
    if (!this.isConnected || this.shadowRoot?.activeElement) return;
    const next = this.renderRoot.querySelectorAll<HTMLButtonElement>('.open');
    const target =
      next[Math.min(index, next.length - 1)] ??
      (this.getRootNode() as ShadowRoot).querySelector<HTMLElement>(
        'select.range,h1'
      );
    if (back) await new Promise(requestAnimationFrame);
    target?.focus({ preventScroll: !back });
  }
  private async choose(pin: PinnedView, remove: boolean): Promise<void> {
    if (this.busy) return;
    const index = this.focusIndex();
    const cache = currentConsoleSession()?.cache;
    if (!cache) return;
    this.busy = true;
    this.error = '';
    const request = (this.request = new AbortController());
    const off = cache.onDispose(() => request.abort());
    try {
      if (remove) await savePin(pin, true);
      else if (!(await openPin(pin, request.signal)))
        this.error = 'This view is no longer available.';
    } catch {
      this.error = 'Could not confirm this view. Try again.';
    } finally {
      off();
      this.busy = false;
      if (index >= 0 && !request.signal.aborted) void this.restore(index);
    }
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
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <ul id="pins" aria-busy=${String(this.busy)} ?hidden=${!open}>
        ${repeat(
          this.pins,
          (pin) => pin.id,
          (pin) =>
            html`<li>
              <button
                type="button"
                class="open"
                data-action="view.open"
                aria-disabled=${String(this.busy)}
                @click=${() => this.choose(pin, false)}
              >
                <span class="name">${pin.name}</span>
                <span class="summary">${pin.summary}</span>
              </button>
              <button
                type="button"
                class="remove"
                data-action="view.unpin"
                aria-disabled=${String(this.busy)}
                aria-label=${`Unpin ${pin.name}, ${pin.summary}`}
                @click=${() => this.choose(pin, true)}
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
