import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import {
  ConsoleWindowedList,
  type ConsoleRow,
} from '../../components/console-windowed-list';
import { listTableStyles } from '../../table';
import { executionSubjectCss } from '../../utils/execution-subject';
import type { FlowListRow } from './flows-view';

/** Use the same scroller, anchors and focus pinning for rows and cards. */
@customElement('flow-windowed-list')
export class FlowWindowedList extends ConsoleWindowedList<FlowListRow> {
  @property({ attribute: false }) header?: unknown;
  @property({ type: Boolean, reflect: true }) phone = false;
  @property({ type: Boolean, reflect: true }) cards = false;
  @property({ type: Boolean, reflect: true }) compact = false;
  @property({ attribute: false }) activate!: (
    row: FlowListRow,
    event: MouseEvent | KeyboardEvent
  ) => void;
  @property({ attribute: false }) select!: (id: string, range: boolean) => void;
  @property({ attribute: false }) selected!: (id: string) => boolean;

  private navigate(event: KeyboardEvent, index: number): void {
    if (event.target !== event.currentTarget || event.defaultPrevented) return;
    const row = this.rows[index];
    switch (event.key) {
      case 'ArrowDown':
        void this.focusRow(index + 1);
        break;
      case 'ArrowUp':
        void this.focusRow(index - 1);
        break;
      case 'Home':
        void this.focusRow(0);
        break;
      case 'End':
        void this.focusRow(this.rows.length - 1);
        break;
      case 'Enter':
        this.lastFocused = row.id;
        this.activate(row, event);
        break;
      case ' ':
        this.select(row.id, event.shiftKey);
        break;
      default:
        return;
    }
    event.preventDefault();
  }

  protected override renderRow(row: ConsoleRow, index: number): unknown {
    return html`<tr
      class="data"
      data-id=${row.id}
      data-selection-id=${row.id}
      tabindex="0"
      aria-selected=${this.selected(row.id)}
      aria-rowindex=${index + 2}
      @keydown=${(event: KeyboardEvent) => this.navigate(event, index)}
      @click=${(event: MouseEvent) => {
        // Pointer activation need not focus a link before the route detaches.
        if ((event.target as Element).closest('.name a'))
          this.lastFocused = row.id;
        if (
          window.getSelection()?.toString() ||
          event
            .composedPath()
            .some(
              (node) =>
                node instanceof HTMLElement &&
                node.matches(
                  'a,button,sl-dropdown,list-select-checkbox,summary,details'
                )
            )
        )
          return;
        this.lastFocused = row.id;
        this.activate(this.rows[index], event);
      }}
      @focusin=${() => {
        this.pinned = this.lastFocused = row.id;
      }}
      @focusout=${() => {
        this.pinned = undefined;
      }}
    >
      ${row.facts}
    </tr>`;
  }

  override render(): unknown {
    return html`<table
        role="grid"
        aria-label="Flows"
        aria-multiselectable="true"
        aria-busy=${this.loading}
        aria-rowcount=${this.count ? this.count.matched + 1 : -1}
      >
        <thead>
          <tr aria-rowindex="1">
            ${this.header}
          </tr>
        </thead>
        <tbody @scroll=${this.handleScroll}>
          ${
            this.loading
              ? Array.from(
                  { length: 12 },
                  () =>
                    html` <tr class="data" aria-hidden="true" data-skeleton-row>
                      <td></td>
                      <td class="name"><span class="stroke"></span></td>
                      <td class="state"><span class="stroke"></span></td>
                      <td class="last"><span class="stroke"></span></td>
                      <td class="action"></td>
                    </tr>`
                )
              : this.renderBody()
          }
        </tbody>
      </table>
      ${
        this.more
          ? html`<button
              class="more"
              aria-disabled=${this.fetching}
              @click=${this.requestMore}
            >
              Load more
            </button>`
          : nothing
      }`;
  }

  static override styles = [
    ...ConsoleWindowedList.styles,
    listTableStyles,
    unsafeCSS(executionSubjectCss),
    css`
      :host {
        /* The host already measures the pane. A size container here offsets
           hoisted menus by the table's position in the viewport. */
        container-type: normal;
        --flow-height: 64px;
        --pad: var(--sl-spacing-x-small);
      }
      :host([compact]) {
        --flow-height: 50px;
      }
      table {
        overflow: visible;
      }
      tr {
        grid-template-columns: var(--flow-columns);
      }
      tr.data {
        cursor: pointer;
        min-height: var(--flow-height);
        padding-block: var(--pad);
      }
      tr.data:focus-visible {
        outline-offset: -2px;
      }
      th,
      td {
        padding-inline: var(--sl-spacing-x-small);
        overflow-wrap: anywhere;
      }
      tr[aria-hidden] .action {
        grid-column: -2;
      }
      tr.data .name {
        min-height: 2.5rem;
      }
      thead tr th:nth-child(n + 4):not(.action) {
        display: table-cell;
      }
      th {
        line-height: normal;
      }
      th.sortable {
        width: auto !important;
      }
      .sort-button {
        padding-inline: var(--sl-spacing-x-small);
      }
      .numeric {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .name a,
      .name .sub,
      .trigger,
      .last-run,
      .last-run-line {
        overflow: hidden;
        white-space: nowrap;
        text-overflow: ellipsis;
      }
      .name a {
        display: block;
        line-height: 1.4;
      }
      .last-run {
        display: flex;
        flex-direction: column;
        text-decoration: none;
      }
      .last-run-line,
      .metadata {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .last-run-line .status-chip {
        flex-shrink: 0;
      }
      .meta,
      .sub,
      .trigger,
      .muted-cell,
      .metadata {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .sub,
      .meta {
        line-height: 1.5;
      }
      .action,
      .check {
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 0;
        width: auto;
      }
      .action button {
        width: var(--hit);
        font-size: var(--console-text-body);
      }
      .check list-select-checkbox {
        min-width: var(--hit);
        min-height: var(--hit);
        justify-content: center;
      }
      .action sl-dropdown {
        text-align: left;
      }
      sl-menu {
        max-height: 60dvh;
        overflow: auto;
      }
      .metadata {
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium);
      }
      .summary {
        display: none;
      }
      :host([cards]) thead {
        display: none;
      }
      :host([cards]) table {
        background: transparent;
      }
      :host([cards]) tr.data {
        border: none;
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
        margin: 0;
        box-shadow: inset 0 -8px var(--console-page);
        grid-template-columns:
          var(--hit) minmax(0, 1fr) auto minmax(0, 1fr)
          var(--hit);
        min-height: 132px;
        padding: var(--sl-spacing-medium);
      }
      :host([cards]) .summary {
        display: block;
        grid-column: 2/-1;
        white-space: normal;
      }
      .summary p {
        margin-block: var(--sl-spacing-x-small);
      }
      .summary a {
        display: inline-flex;
        align-items: center;
        min-height: var(--hit);
      }
      :host([cards]:not([phone])) td.trigger {
        display: none;
      }
      :host([cards]) .name a {
        white-space: normal;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .name a,
        .last-run,
        .numeric a {
          display: flex;
          justify-content: center;
          min-height: var(--hit);
          min-width: var(--hit);
        }
        .name a,
        .numeric a {
          align-items: center;
          justify-content: flex-start;
        }
        sl-menu-item::part(base) {
          min-height: var(--hit);
        }
      }
      :host([phone]) {
        thead {
          display: none;
        }
        tr.data {
          grid-template-columns: var(--hit) minmax(0, 1fr) 5rem var(--hit);
          grid-template-rows: minmax(44px, auto) minmax(44px, auto);
          min-height: 106px;
          padding: var(--pad) 0;
        }
        tr.data .name,
        tr[aria-hidden] .name {
          min-height: 44px;
        }
        .name {
          grid-area: 1/2;
        }
        .name a {
          white-space: normal;
        }
        .sub {
          display: none;
        }
        .state {
          grid-area: 1/3;
        }
        .action {
          grid-area: 1/4;
        }
        .trigger {
          grid-area: 2/2;
          white-space: normal;
        }
        .last {
          grid-area: 2/3/3/5;
        }
        .execution-subject {
          display: none;
        }
        .last-run-line {
          white-space: normal;
        }
        .metadata {
          gap: var(--sl-spacing-x-small);
        }
        .summary {
          grid-area: 3/2/4/5;
          padding-bottom: var(--sl-spacing-medium);
        }
        .check {
          grid-area: 1/1;
        }
      }
    `,
  ];
}
