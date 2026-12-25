import { disclose } from '../console-motion';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { ifDefined } from 'lit/directives/if-defined.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { pressConsoleLink } from '../console-transition';
import type { ConsoleCount } from '../console-paging';

export interface ConsoleColumn {
  label: string;
  numeric?: boolean;
  /** Keep a consequence or multi-line fact readable in the collapsed row. */
  wrap?: boolean;
  sort?: string;
  /** Sort the largest first on the first press, for figures. */
  descendingFirst?: boolean;
}

/** The longest name two lines of a name column hold. */
const NAME_LENGTH = 88;

/**
 * A name that is too long for its row loses its middle, never its end: names
 * made from one template differ in their last part.
 */
export function shortName(name: string): string {
  if (name.length <= NAME_LENGTH) return name;
  // Cut between words where one ends nearby.
  const start = name.slice(0, NAME_LENGTH - 30).replace(/\s+\S{0,11}$/, '');
  const end = name.slice(-28).replace(/^\S{0,11}\s+/, '');
  return `${start} … ${end}`;
}

export interface ListAnchor {
  id: string;
  offset: number;
  focus?: string;
}

/** Where the list stands, and how far it can scroll, in pixels. */
export interface ListScroll {
  top: number;
  spare: number;
}

export interface ConsoleRow {
  id: string;
  name: string;
  /** Accessible name, when it says more than the visible one. */
  label?: string;
  href: string;
  /** Before the name: a checkbox, or the room one takes on other rows. */
  select?: unknown;
  /** A chip next to the name. */
  mark?: unknown;
  /** State, primary metadata, then any lower priority facts. */
  facts: readonly unknown[];
  busy?: boolean;
  warm?: () => void;
  actions?: unknown;
  /** A full-width compound row, with the same window and anchor handling. */
  content?: unknown;
  /** Intercept plain clicks for in-place disclosure. Keep the link shareable. */
  activate?: () => void;
  annotation?: unknown;
  /** Additional summary when the lower-priority columns move to details. */
  compactSummary?: unknown;
  /**
   * Repeat the row's facts in its expanded details (default). Rows whose
   * facts already show as columns can turn this off where they are visible.
   */
  detailFacts?: boolean;
}

const narrowRows = css`
  .compact-summary {
    display: inline;
  }
  .fact:nth-child(n + 4),
  thead {
    display: none;
  }
  tr {
    grid-template-columns: minmax(0, 1fr) auto auto;
    grid-template-rows: auto auto;
  }
  .sort {
    display: var(--console-narrow-sort, block);
  }
  .action {
    grid-area: 1/3/3/4;
    padding-inline: 0 var(--sl-spacing-2x-small);
    width: var(--hit);
  }
  .data {
    min-height: calc(var(--hit) + 2rem);
  }
  .fact:nth-child(2) {
    width: 6rem;
    text-align: right;
  }
  .fact:nth-child(3) {
    grid-area: 2/1/3/3;
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    padding-bottom: var(--sl-spacing-x-small);
    line-height: 1.25rem;
    min-height: 1.25rem;
    text-align: left;
  }
  .label {
    display: inline;
  }
  .fact:nth-child(2) .label {
    display: none;
  }
  .action button,
  .action .stroke {
    width: var(--hit);
  }
`;

/** One keyed table at every width, including its initial static placeholders. */
@customElement('console-windowed-list')
export class ConsoleWindowedList<
  Row extends { id: string } = ConsoleRow,
> extends LitElement {
  @property({ attribute: false }) columns: readonly ConsoleColumn[] = [];
  @property({ attribute: false }) rows: readonly Row[] = [];
  /** Keep templates and formatting proportional to the viewport, even on refresh. */
  @property({ attribute: false }) present!: (
    row: Row,
    index: number
  ) => ConsoleRow;
  @property({ attribute: false }) count?: ConsoleCount;
  @property({ type: Boolean, reflect: true }) compact = false;
  @property() label = '';
  @property() sort = '';
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) more = false;
  @property({ type: Boolean }) fetching = false;
  @state() private expanded?: string;
  @state() private first = 0;
  @state() private end = 20;
  @state() protected pinned?: string;
  protected lastFocused?: string;
  // A detached scroller reports zero in disconnectedCallback.
  private lastScrollTop = 0;

  private heights = new Map<string, number>();
  private offsets = [0];
  private positions = new Map<string, number>();
  private pendingAnchor?: ListAnchor;
  private focusAfterLoad?: number;

  private get scroller(): HTMLElement | null {
    return this.renderRoot.querySelector('tbody');
  }

  private resizeFrame?: number;
  private observer = new ResizeObserver(() => {
    if (this.resizeFrame !== undefined) return;
    this.resizeFrame = requestAnimationFrame(() => {
      this.resizeFrame = undefined;
      const anchor = this.anchor();
      let changed = false;
      for (const row of this.renderRoot.querySelectorAll<HTMLElement>(
        'tr.data'
      )) {
        const height = row.offsetHeight;
        if (
          row.dataset.id &&
          height &&
          this.heights.get(row.dataset.id) !== height
        ) {
          this.heights.set(row.dataset.id, height);
          changed = true;
        }
      }
      if (changed) {
        this.measure();
        if (anchor)
          this.pendingAnchor ??= { id: anchor.id, offset: anchor.offset };
        this.requestUpdate();
      }
      this.windowRows();
    });
  });

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated) this.requestUpdate();
  }

  disconnectedCallback(): void {
    this.observer.disconnect();
    if (this.resizeFrame !== undefined) cancelAnimationFrame(this.resizeFrame);
    this.resizeFrame = undefined;
    super.disconnectedCallback();
  }

  /** Approximate offscreen rows using the most common collapsed height. */
  private measure(): void {
    const estimate =
      this.renderRoot.querySelector<HTMLElement>('tr.data:not(.open)')
        ?.offsetHeight || 50;
    this.offsets = [0];
    this.positions.clear();
    this.rows.forEach((row, i) => {
      this.positions.set(row.id, i);
      this.offsets.push(
        this.offsets[i] + (this.heights.get(row.id) ?? estimate)
      );
    });
  }

  private indexAt(y: number): number {
    let lo = 0,
      hi = this.offsets.length - 1;
    while (lo < hi) {
      const mid = Math.floor((lo + hi + 1) / 2);
      if (this.offsets[mid] <= y) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }

  anchor(): ListAnchor | undefined {
    const top = this.isConnected
      ? (this.scroller?.scrollTop ?? 0)
      : this.lastScrollTop;
    const i = this.indexAt(top);
    const id = this.rows[i]?.id;
    return id
      ? {
          id,
          offset: top - this.offsets[i],
          focus: this.pinned ?? this.lastFocused,
        }
      : undefined;
  }

  async restore(anchor: ListAnchor): Promise<void> {
    await this.updateComplete;
    if (!this.isConnected) return;
    // A tall phone row can have an offset larger than the initial estimate.
    this.measure();
    this.pendingAnchor = anchor;
    this.requestUpdate();
    await this.updateComplete;
  }

  protected willUpdate(changes: PropertyValues): void {
    if (changes.has('compact')) this.heights.clear();
    if (changes.has('rows') || changes.has('compact')) {
      const before = changes.has('rows')
        ? (changes.get('rows') as Row[] | undefined)
        : this.rows;
      const top = this.scroller?.scrollTop ?? 0;
      const index = this.indexAt(top);
      if (before?.[index] && top > 0) {
        this.pendingAnchor ??= {
          id: before[index].id,
          offset: top - this.offsets[index],
        };
      }
      if (this.first >= this.rows.length) {
        this.first = 0;
        this.end = 20;
      }
      this.measure();
      for (const id of this.heights.keys())
        if (!this.positions.has(id)) this.heights.delete(id);
    }
  }

  protected updated(): void {
    const body = this.scroller;
    if (!body) return;
    this.observer.disconnect();
    this.observer.observe(body);
    for (const row of body.querySelectorAll('tr.data'))
      this.observer.observe(row);
    let focus = this.pendingAnchor?.focus;
    const target =
      this.pendingAnchor && this.positions.get(this.pendingAnchor.id);
    if (target !== undefined)
      body.scrollTop = Math.min(
        this.offsets[target] + this.pendingAnchor!.offset,
        this.offsets[target + 1] - 1
      );
    this.pendingAnchor = undefined;
    if (this.focusAfterLoad !== undefined && !this.fetching) {
      const index = this.focusAfterLoad;
      this.focusAfterLoad = undefined;
      if (this.rows[index]) {
        body.scrollTop = this.offsets[index];
        focus = this.rows[index].id;
      }
    }
    if (focus && this.positions.has(focus)) {
      queueMicrotask(() => {
        this.windowRows();
        this.pinned = focus;
        void this.updateComplete.then(() => {
          const row = this.renderRoot.querySelector(
            `[data-id="${CSS.escape(focus!)}"]`
          );
          const root = row?.querySelector('.compound > *')?.shadowRoot ?? row;
          root
            ?.querySelector<HTMLElement>(
              'a, button:not([disabled]), input, summary, [data-row-focus]'
            )
            ?.focus({ preventScroll: true });
        });
      });
    }
  }

  /** Bring an offscreen item into the window before keyboard focus moves. */
  protected async focusRow(index: number): Promise<void> {
    const body = this.scroller;
    const id = this.rows[index]?.id;
    if (!body || !id) return;
    if (this.offsets[index] < body.scrollTop)
      body.scrollTop = this.offsets[index];
    else if (this.offsets[index + 1] > body.scrollTop + body.clientHeight)
      body.scrollTop = this.offsets[index + 1] - body.clientHeight;
    this.windowRows();
    await this.updateComplete;
    body.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`)?.focus();
  }

  private windowRows(): void {
    const body = this.scroller;
    if (!body || this.loading) return;
    this.lastScrollTop = body.scrollTop;
    this.first = Math.max(0, this.indexAt(body.scrollTop) - 4);
    this.end = Math.min(
      this.rows.length,
      this.indexAt(body.scrollTop + body.clientHeight) + 5
    );
  }

  protected handleScroll(): void {
    this.windowRows();
    const body = this.scroller!;
    this.dispatchEvent(
      new CustomEvent<ListScroll>('list-scroll', {
        bubbles: true,
        composed: true,
        detail: {
          top: body.scrollTop,
          spare: body.scrollHeight - body.clientHeight,
        },
      })
    );
    if (
      body.scrollTop > 0 &&
      body.scrollTop + body.clientHeight >= body.scrollHeight - 100
    )
      this.requestMore();
  }

  protected requestMore(event?: MouseEvent): void {
    if (!this.more || this.fetching) return;
    if (event?.detail === 0) this.focusAfterLoad = this.rows.length;
    this.dispatchEvent(new CustomEvent('load-more'));
  }

  /** A name link may disclose the same details as the row menu. */
  toggleDetails(id: string, open = this.expanded !== id): void {
    this.expanded = open ? id : undefined;
  }

  private nextSort(column: ConsoleColumn): string {
    const up = column.sort!,
      down = '-' + up;
    return this.sort === (column.descendingFirst ? down : up)
      ? column.descendingFirst
        ? up
        : down
      : column.descendingFirst
        ? down
        : up;
  }

  private sortBy(sort: string): void {
    this.dispatchEvent(new CustomEvent('sort-change', { detail: sort }));
  }

  protected renderRow(row: ConsoleRow, index: number): unknown {
    const open = this.expanded === row.id;
    const detailId = 'row-' + index;
    return html`<tr
      class="data ${open ? 'open' : ''}"
      data-id=${row.id}
      data-selection-id=${ifDefined(row.select === undefined ? undefined : row.id)}
      aria-rowindex=${index + 2}
      @focusin=${() => {
        this.pinned = this.lastFocused = row.id;
      }}
      @focusout=${() => {
        this.pinned = undefined;
      }}
    >
      ${this.renderCells(row, index, open, detailId)}
    </tr>`;
  }

  /** Specialized tables can supply cells while keeping row identity and focus. */
  protected renderCells(
    row: ConsoleRow,
    _index: number,
    open: boolean,
    detailId: string
  ): unknown {
    if (row.content !== undefined) {
      return html`<td class="compound" colspan=${this.columns.length + 1}>
        ${row.content}
      </td>`;
    }
    const link = html`<a
      href=${row.href}
      aria-label=${ifDefined(row.label)}
      aria-busy=${ifDefined(row.busy ? 'true' : undefined)}
      @click=${(event: MouseEvent) => {
        if (
          !row.activate ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey ||
          event.metaKey ||
          event.button
        )
          return;
        event.preventDefault();
        event.stopPropagation();
        row.activate();
      }}
      @pointerdown=${pressConsoleLink}
      @pointerenter=${row.warm ?? nothing}
      @focus=${row.warm ?? nothing}
      >${shortName(row.name)}</a
    >`;
    return html`
      <td class="name">
        ${
          row.select === undefined && !row.mark
            ? link
            : html`<div class="title">
                ${row.select}
                <div>${link}${row.mark}</div>
              </div>`
        }${row.annotation}
      </td>
      ${row.facts.map((value, i) => html`<td class="fact ${this.columns[i + 1]?.wrap ? 'wrap' : ''} ${this.columns[i + 1]?.numeric ? 'number' : ''}"><span class="label">${this.columns[i + 1]?.label} · </span>${value}${i === 1 && row.compactSummary ? html`<span class="compact-summary">${row.compactSummary}</span>` : nothing}</td>`)}
      <td class="action">
        <button
          type="button"
          aria-expanded=${open}
          aria-controls=${ifDefined(open ? detailId : undefined)}
          aria-label=${'Actions and details for ' + (row.label ?? row.name)}
          @click=${() => {
            this.toggleDetails(row.id);
          }}
        >
          •••
        </button>
      </td>
      ${disclose(
        open,
        () =>
          html`<td id=${detailId} class="details">
            <strong>${row.name}</strong>
            ${row.detailFacts === false ? nothing : row.facts.map((value, i) => html`<div>${this.columns[i + 1]?.label} · ${value}</div>`)}
            ${row.actions}
          </td>`
      )}
    `;
  }

  protected renderBody(): unknown {
    if (this.loading)
      return Array.from(
        { length: 16 },
        () =>
          html`<tr class="data" aria-hidden="true" data-skeleton-row>
            ${(this.columns.length ? this.columns : [{}, {}]).map((_, i) => html`<td class=${i === 0 ? 'name' : 'fact'}><span class="stroke"></span></td>`)}
            <td class="action"><span class="stroke"></span></td>
          </tr>`
      );
    const indexes = Array.from(
      { length: Math.max(0, this.end - this.first) },
      (_, i) => this.first + i
    );
    const pinned = this.pinned && this.positions.get(this.pinned);
    if (typeof pinned === 'number' && !indexes.includes(pinned)) {
      if (pinned < this.first) indexes.unshift(pinned);
      else indexes.push(pinned);
    }
    const parts: Array<{ row?: ConsoleRow; index: number; height?: number }> =
      [];
    let next = 0;
    for (const index of indexes) {
      if (!this.rows[index]) continue;
      if (index > next)
        parts.push({
          index: next,
          height: this.offsets[index] - this.offsets[next],
        });
      const item = this.rows[index];
      const row = this.present(item, index);
      parts.push({ index, row });
      next = index + 1;
    }
    if (next < this.rows.length)
      parts.push({
        index: next,
        height: this.offsets[this.rows.length] - this.offsets[next],
      });
    return repeat(
      parts,
      (part) => part.row?.id ?? part.index,
      (part) =>
        part.row
          ? this.renderRow(part.row, part.index)
          : html`<tr
              aria-hidden="true"
              style=${'height:' + part.height + 'px'}
            ></tr>`
    );
  }

  render(): unknown {
    const sorts = this.columns.filter((c) => c.sort);
    return html` ${
        sorts.length
          ? html`<label class="sort" part="narrow-sort"
              >Sort by
              <select
                .value=${this.sort}
                @change=${(e: Event) => this.sortBy((e.target as HTMLSelectElement).value)}
              >
                ${sorts.map(
                  (c) =>
                    html`<option
                        value=${c.sort!}
                        ?selected=${this.sort === c.sort}
                      >
                        ${c.label}
                      </option>
                      <option
                        value=${'-' + c.sort}
                        ?selected=${this.sort === '-' + c.sort}
                      >
                        ${c.label} descending
                      </option>`
                )}
              </select></label
            >`
          : nothing
      }
      <table
        aria-label=${this.label}
        aria-busy=${this.loading}
        aria-rowcount=${this.count ? this.count.matched + 1 : -1}
        style=${'--extra:' + 'minmax(0,1fr) '.repeat(Math.max(0, this.columns.length - 3))}
      >
        <thead ?hidden=${!this.columns.length}>
          <tr aria-rowindex="1">
            ${this.columns.map(
              (c) =>
                html`<th
                  scope="col"
                  class=${c.numeric ? 'number' : ''}
                  aria-sort=${ifDefined(!c.sort ? undefined : this.sort === c.sort ? 'ascending' : this.sort === '-' + c.sort ? 'descending' : 'none')}
                >
                  ${c.sort ? html`<button part="sort" @click=${() => this.sortBy(this.nextSort(c))}>${c.label}</button>` : c.label}
                </th>`
            )}
            <th scope="col" class="action">Actions</th>
          </tr>
        </thead>
        <tbody @scroll=${this.handleScroll}>
          ${this.renderBody()}
        </tbody>
      </table>
      ${this.more ? html`<button class="more" aria-disabled=${this.fetching} @click=${this.requestMore}>Load more</button>` : nothing}`;
  }
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        container-type: inline-size;
        min-width: 0;
        font-size: var(--console-text-body);
        --hit: 32px;
      }
      thead[hidden] {
        display: none;
      }
      td.compound {
        grid-column: 1/-1;
        padding: 0;
      }
      tr.data:has(.compound) {
        grid-template-rows: auto;
        min-height: 0;
      }
      :host([embedded]) table {
        border-radius: 0;
        background: transparent;
      }
      table,
      thead,
      tbody {
        display: block;
        width: 100%;
      }
      table {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        border-spacing: 0;
        overflow: hidden;
      }
      tbody {
        max-height: var(--console-list-height, 60dvh);
        overflow: auto;
        overflow-anchor: none;
      }
      tr {
        display: grid;
        grid-template-columns: var(
          --console-columns,
          minmax(0, 2fr) minmax(0, 1fr) minmax(0, 1.5fr) var(--extra) 5rem
        );
        align-items: center;
      }
      th,
      td {
        padding: 0 var(--sl-spacing-small);
        min-width: 0;
        text-align: left;
      }
      th {
        line-height: 2.5rem;
        font-weight: var(--sl-font-weight-semibold);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .data {
        box-sizing: border-box;
        border-top: 1px solid var(--console-hairline);
        min-height: calc(var(--hit) + 1rem);
      }
      :host([compact]) .data {
        min-height: var(--hit);
      }
      :host([compact]) .name {
        padding-block: 0;
      }
      tr:has(.action:nth-child(3)) {
        grid-template-columns: minmax(0, 2fr) minmax(0, 1fr) 5rem;
      }
      .data:hover {
        background: var(--console-hover-tint);
      }
      .fact {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .name a {
        overflow-wrap: anywhere;
      }
      .fact.wrap {
        white-space: normal;
        overflow-wrap: break-word;
        line-height: 1.4;
        padding-block: var(--sl-spacing-x-small);
      }
      /* A second, quieter line of a wrapping fact. */
      .fact.wrap small {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      /* A chip that fills its cell must not end in a clipped "…". */
      .fact:has(sl-badge) {
        text-overflow: clip;
      }
      .fact.wrap .line {
        display: block;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .compact-summary {
        display: none;
      }
      .name a,
      .stroke {
        display: block;
      }
      tr[aria-hidden] .name,
      tr[aria-hidden] .action {
        height: var(--hit);
        display: grid;
        align-items: center;
      }
      .name a {
        line-height: 1.35;
        padding-block: calc((var(--hit) - 1.35em) / 2);
        font-weight: var(--sl-font-weight-semibold);
      }
      :host([records]) .name {
        overflow-wrap: anywhere;
        padding-block: var(--sl-spacing-x-small);
      }
      :host([records]) .name a {
        display: flex;
        align-items: center;
        white-space: normal;
        color: inherit;
        line-height: 1.4;
        min-height: var(--hit);
        font-weight: 500;
      }
      :host([records]) .name > a:not(:first-child) {
        color: var(--console-link-color);
        font-size: var(--console-text-meta);
      }
      .title,
      .title > div {
        display: flex;
        align-items: center;
        min-width: 0;
      }
      .title > div {
        flex-wrap: wrap;
        column-gap: var(--sl-spacing-x-small);
      }
      .title a {
        min-width: 0;
      }
      .name a.pending,
      :host([records]) .name a[aria-busy],
      :host([records]) .name a:active {
        background: var(--console-hover-tint);
      }
      :host([records]) .name a:hover {
        color: var(--console-link-color);
      }
      :host([records]) .name span,
      :host([records]) .fact {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      :host([records]) sl-badge {
        max-width: 100%;
      }
      .stroke {
        height: var(--sl-spacing-small);
        width: 80%;
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-small);
      }
      .action button {
        box-sizing: border-box;
        padding: 0;
      }
      .number {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .action {
        text-align: center;
      }
      button,
      select {
        font: inherit;
        cursor: pointer;
        min-height: var(--hit);
        min-width: var(--hit);
        color: inherit;
        background: var(--console-button-face);
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
      }
      .action button,
      th button {
        background: transparent;
        border: none;
      }
      button:hover {
        background: var(--console-hover-tint);
      }
      .details a {
        display: inline-flex;
        min-height: var(--hit);
        min-width: var(--hit);
        align-items: center;
      }
      .details button {
        margin-right: var(--sl-spacing-medium);
      }
      .more {
        display: block;
        margin: var(--sl-spacing-small) auto;
      }
      .details {
        grid-column: 1/-1;
        white-space: normal;
        overflow-wrap: anywhere;
        line-height: 1.6;
        padding-block: var(--sl-spacing-small);
      }
      .label,
      .sort {
        display: none;
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --hit: 44px;
        }
      }
      @media (max-width: 1199px) {
        .compact-summary {
          display: inline;
        }
        tr {
          grid-template-columns:
            minmax(0, 2fr) minmax(0, 1fr) minmax(0, 1.5fr)
            5rem;
        }
        .fact:nth-child(n + 4),
        th:nth-child(n + 4):not(.action) {
          display: none;
        }
      }
      @media (max-width: 767px) {
        ${narrowRows}
      }
      @container (max-width:620px) {
        ${narrowRows}
      }
    `,
  ];
}
