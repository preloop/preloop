import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

/** One order a list can be read in: the value it sends and what it says. */
export type SortChoice = readonly [value: string, label: string];

/** Both directions of each sortable column, as the phone list offers them. */
export function sortChoices(
  columns: readonly { label: string; sort?: string }[]
): SortChoice[] {
  return columns.flatMap(({ label, sort }) =>
    sort
      ? ([
          [sort, label],
          ['-' + sort, label + ' descending'],
        ] as SortChoice[])
      : []
  );
}

/**
 * The secondary controls of a `.page-bar`.
 *
 * On a wide screen they stand in the bar as if this element were not there.
 * On a phone they wait behind one "Filters" button, with the sort order, so
 * the rows start on the first screen. The controls stay in the page's own
 * markup: this only decides where they are drawn.
 *
 * A control with `class="wide-only"` leaves the phone panel, for the button
 * that opens further fields on a wide screen: `open-change` opens them there.
 *
 * @fires sort-change - The order picked in the phone panel.
 * @fires open-change - Whether the phone panel is open.
 */
@customElement('page-filters')
export class PageFilters extends LitElement {
  /** How many filters are set, named on the button. */
  @property({ type: Number }) active = 0;
  @property({ attribute: false }) sorts: readonly SortChoice[] = [];
  @property() sort = '';
  @state() private open = false;

  private keydown = (event: KeyboardEvent): void => {
    if (event.key !== 'Escape' || !this.open || event.defaultPrevented) return;
    this.toggle();
    this.renderRoot.querySelector<HTMLElement>('.toggle')?.focus();
  };

  private toggle(): void {
    this.open = !this.open;
    this.dispatchEvent(new CustomEvent('open-change', { detail: this.open }));
  }

  render(): unknown {
    return html`<button
        class="toggle"
        type="button"
        aria-expanded=${String(this.open)}
        aria-controls="panel"
        @click=${this.toggle}
      >
        Filters${this.active ? ' · ' + this.active : ''}
      </button>
      <div
        id="panel"
        role="group"
        aria-label="Filters"
        ?data-open=${this.open}
        @keydown=${this.keydown}
      >
        <slot></slot>
        ${
          this.sorts.length
            ? html`<label class="sort"
                >Sort by<select
                  @change=${(e: Event) =>
                    this.dispatchEvent(
                      new CustomEvent('sort-change', {
                        detail: (e.target as HTMLSelectElement).value,
                        bubbles: true,
                        composed: true,
                      })
                    )}
                >
                  ${this.sorts.map(([value, label]) => html`<option value=${value} ?selected=${value === this.sort}>${label}</option>`)}
                </select></label
              >`
            : nothing
        }
      </div>`;
  }

  static styles = css`
    :host,
    #panel {
      display: contents;
    }
    .toggle,
    .sort {
      display: none;
    }
    @media (max-width: 767px) {
      .toggle {
        display: inline-flex;
        align-items: center;
        flex: none;
        min-height: 44px;
        padding: 0 12px;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-button-face);
        color: inherit;
        font: inherit;
        font-size: var(--console-text-meta);
        font-weight: 500;
        cursor: pointer;
      }
      .toggle:focus-visible,
      select:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: 1px;
      }
      #panel {
        display: none;
      }
      #panel[data-open] {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        align-items: center;
        gap: 8px;
        flex: 1 0 100%;
        order: 1;
        min-width: 0;
      }
      #panel ::slotted(*) {
        min-width: 0 !important;
        max-width: 100% !important;
      }
      #panel ::slotted(:is(select, sl-select, sl-dropdown, input)) {
        width: 100% !important;
      }
      #panel ::slotted(.wide-only) {
        display: none !important;
      }
      #panel ::slotted(.wide) {
        grid-column: 1 / -1;
      }
      .sort {
        display: flex;
        align-items: center;
        gap: 8px;
        grid-column: 1 / -1;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        white-space: nowrap;
      }
      select {
        flex: 1;
        min-width: 0;
        height: 44px;
        padding: 0 10px;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        background: transparent;
        color: var(--console-body-color);
        font: inherit;
      }
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    'page-filters': PageFilters;
  }
}
