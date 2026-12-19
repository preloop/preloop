import { css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import {
  ConsoleWindowedList,
  type ConsoleRow,
} from '../../components/console-windowed-list';
import {
  KIND_TITLES,
  connectionWords,
  mapName,
  type MapKind,
  type MapNode,
} from '../../console-map-api';

export type MapTableRow =
  | MapNode
  | { id: string; kind: MapKind; group: string; count: string }
  | {
      id: string;
      kind: MapKind;
      more: string;
      pending: boolean;
      failed: boolean;
    };

/** Keep group headings and paging controls in the same measured window as links. */
@customElement('home-map-table')
export class HomeMapTable extends ConsoleWindowedList<MapTableRow> {
  @property() selected = '';
  @property({ attribute: false }) activate!: (
    event: MouseEvent,
    node: MapNode
  ) => void;
  @property({ attribute: false }) load!: (kind: MapKind) => void;

  private moreObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting && entry.target.isConnected) {
        const kind = (entry.target as HTMLElement).dataset.more as MapKind;
        this.moreObserver.unobserve(entry.target);
        this.load(kind);
      }
    }
  });

  override disconnectedCallback(): void {
    this.moreObserver.disconnect();
    super.disconnectedCallback();
  }

  protected override willUpdate(changes: PropertyValues): void {
    super.willUpdate(changes);
    // Paging can replace the focused button or move it a full page away.
    // Continue on the first new link, unless the reader has moved elsewhere.
    const button = this.shadowRoot?.activeElement;
    if (!button?.matches('[data-more]') || !changes.has('rows')) return;
    const before = changes.get('rows') as MapTableRow[];
    const index = before.findIndex(
      (row) => row.id === button.closest('tr')?.dataset.id
    );
    const next = this.rows[index];
    if (next && 'name' in next && next.kind === before[index].kind)
      void this.updateComplete.then(() => {
        if (
          this.isConnected &&
          (!button.isConnected || this.shadowRoot?.activeElement === button)
        )
          void this.focusItem(next.id);
      });
  }

  protected override updated(): void {
    super.updated();
    this.moreObserver.disconnect();
    for (const button of this.renderRoot.querySelectorAll(
      '[data-more]:not([aria-disabled=true],[data-failed])'
    ))
      this.moreObserver.observe(button);
  }

  override present = (item: MapTableRow): ConsoleRow => ({
    id: item.id,
    name: '',
    href: '',
    facts: [],
  });

  async focusItem(id: string): Promise<boolean> {
    const index = this.rows.findIndex((row) => row.id === id);
    if (index < 0) return false;
    await this.focusRow(index);
    const item = this.renderRoot.querySelector<HTMLElement>(
      `[data-id="${CSS.escape(id)}"] :is(a,button)`
    );
    item?.focus();
    return !!item;
  }

  private move(event: KeyboardEvent): void {
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey)
      return;
    const id = (event.target as Element).closest<HTMLElement>('[data-id]')
      ?.dataset.id;
    const at = this.rows.findIndex((row) => row.id === id);
    if (at < 0) return;
    const step = ['ArrowUp', 'ArrowLeft', 'End'].includes(event.key) ? -1 : 1;
    let index = at + step;
    switch (event.key) {
      case 'Home':
        index = 0;
        break;
      case 'End':
        index = this.rows.length - 1;
        break;
      case 'ArrowLeft':
      case 'ArrowRight':
        while (this.rows[index]?.kind === this.rows[at].kind) index += step;
        break;
      case 'ArrowUp':
      case 'ArrowDown':
        break;
      default:
        return;
    }
    event.preventDefault();
    while (this.rows[index] && 'group' in this.rows[index]) index += step;
    if (this.rows[index]) void this.focusItem(this.rows[index].id);
  }

  protected override renderCells(_row: ConsoleRow, index: number): unknown {
    const row = this.rows[index];
    if ('group' in row)
      return html`<th colspan="3" class="group">
        ${row.group} <span>· ${row.count}</span>
      </th>`;
    if ('more' in row)
      return html`<td colspan="3" class="paging">
        <button
          data-more=${row.kind}
          ?data-failed=${row.failed}
          aria-disabled=${row.pending}
          @click=${() => this.load(row.kind)}
        >
          ${row.failed ? 'Retry · ' : nothing}${row.more}
        </button>
      </td>`;
    const detail = connectionWords(row);
    return html`<td>
        <a
          href=${row.href ?? '#'}
          data-node=${row.id}
          aria-current=${this.selected === row.id ? 'true' : 'false'}
          aria-label="${mapName(row)}, ${row.state}, ${KIND_TITLES[row.kind]}"
          @click=${(event: MouseEvent) => this.activate(event, row)}
          >${mapName(row)}</a
        >
      </td>
      <td>${row.state}</td>
      <td class="connection">${detail}</td>`;
  }

  override render(): unknown {
    return html`<table
      aria-label="Map by type"
      aria-busy=${this.loading}
      aria-rowcount=${this.loading || this.rows.some((row) => 'more' in row) ? -1 : this.rows.length + 1}
    >
      <thead>
        <tr aria-rowindex="1">
          <th scope="col">Name</th>
          <th scope="col">State</th>
          <th scope="col">Connection or evidence</th>
        </tr>
      </thead>
      <tbody @keydown=${this.move} @scroll=${this.handleScroll}>
        ${this.renderBody()}
      </tbody>
    </table>`;
  }

  static override styles = [
    ...ConsoleWindowedList.styles,
    css`
      tr {
        grid-template-columns: minmax(0, 2fr) minmax(0, 1fr) minmax(0, 2fr);
      }
      th,
      td {
        padding-inline: var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .group,
      .paging {
        grid-column: 1/-1;
      }
      .group {
        color: inherit;
        font-weight: 600;
        line-height: 1.5;
      }
      .group span,
      .connection {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        font-weight: 400;
      }
      .data:has(.group) {
        min-height: 36px;
        border-block-start: 1px solid var(--console-hairline);
      }
      .data:has(.group):hover {
        background: none;
      }
      .data {
        min-height: var(--hit);
        padding-block: var(--sl-spacing-2x-small);
      }
      .data a,
      .paging button {
        display: inline-flex;
        align-items: center;
        min-height: var(--hit);
        min-width: 44px;
        color: var(--console-link-color);
        overflow-wrap: anywhere;
        text-decoration: none;
      }
      .paging button {
        background: none;
        border: none;
        padding: 0;
      }
      .data a:hover,
      .data a:focus-visible {
        text-decoration: underline;
      }
      @container (max-width:620px) {
        tr {
          grid-template-columns: minmax(0, 1fr) minmax(0, auto);
          grid-template-rows: auto;
        }
        td:nth-child(2) {
          text-align: right;
          padding-left: 0;
        }
        .connection {
          grid-column: 1/-1;
          padding-bottom: var(--sl-spacing-x-small);
        }
      }
    `,
  ];
}
declare global {
  interface HTMLElementTagNameMap {
    'home-map-table': HomeMapTable;
  }
}
