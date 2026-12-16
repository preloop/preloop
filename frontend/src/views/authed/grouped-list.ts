/**
 * What the grouped Work pages (Runs, Flows, Runners) share: one cursor chain
 * per list that paints cached pages first and refreshes behind them, the
 * place a reader left on each page, and the page frame's styles.
 */
import { css, html, nothing, unsafeCSS, type TemplateResult } from 'lit';
import { CONSOLE_PAGE_SIZE } from '../../console-paging';
import type { ConsoleReadCache } from '../../console-read-cache';
import type { CursorList } from '../../run-groups-api';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';

export type Filters = Readonly<
  Record<string, string | number | boolean | readonly string[]>
>;

/** Drop unset values so equal filters always produce the same cache key. */
export function cleanFilters(filters: object): Filters {
  const clean: Record<string, string | number | boolean | readonly string[]> =
    {};
  for (const [name, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue;
    if (Array.isArray(value) && !value.length) continue;
    clean[name] = value as string;
  }
  return clean;
}

/**
 * One server-paged list (the groups of a page, or the members of one open
 * group) with its own cursor. Cached pages paint at once and are refreshed in
 * the background; "Show more" follows the next cursor.
 */
export class CursorChain<T extends { id?: string; key?: string }> {
  rows: T[] = [];
  next: string | null = null;
  loading = false;
  failed = false;
  ready = false;
  pages = 0;
  private readonly lifetime = new AbortController();
  private generation = 0;
  private moreFailed = false;
  savedAt?: number;

  constructor(
    private readonly cache: ConsoleReadCache,
    private readonly resource: string,
    private readonly filters: Filters,
    private readonly read: (
      cursor: string | null,
      limit: number,
      signal: AbortSignal
    ) => Promise<CursorList<T>>,
    private readonly changed: () => void,
    private readonly seen?: (page: CursorList<T>) => void
  ) {}

  get hasMore(): boolean {
    return this.next !== null;
  }

  dispose(): void {
    this.generation++;
    this.lifetime.abort();
  }

  /** Keep the last authorized rows visible while a fresh snapshot loads. */
  retain(previous: CursorChain<T>): void {
    this.rows = previous.rows;
    this.pages = previous.pages;
    this.savedAt = previous.savedAt;
    this.ready = previous.ready;
    // A prior snapshot's next cursor cannot be followed on a fresh one.
    this.next = null;
  }

  /** Paint any cached chain, then refresh `pages` pages from the start. */
  async load(pages = 1): Promise<void> {
    if (this.cache.disposed || this.lifetime.signal.aborted) return;
    const generation = ++this.generation;
    if (!this.ready) {
      let cursor: string | null = null;
      const rows: T[] = [];
      for (let index = 0; index < pages; index++) {
        const hit: { value: CursorList<T>; savedAt: number } | undefined =
          this.cache.peek<CursorList<T>>(this.query(cursor));
        if (!hit) break;
        if (index === 0) {
          this.seen?.(hit.value);
          this.savedAt = hit.savedAt;
        }
        rows.push(...hit.value.items);
        cursor = hit.value.next_cursor;
        this.next = cursor;
        this.pages = index + 1;
        this.ready = true;
        if (cursor === null) break;
      }
      if (this.ready) this.rows = rows;
    }
    this.moreFailed = false;
    this.loading = true;
    this.failed = false;
    this.changed();
    try {
      const rows: T[] = [];
      let cursor: string | null = null;
      let count = 0;
      do {
        const page = await this.fetch(cursor);
        if (generation !== this.generation) return;
        if (count === 0) this.seen?.(page);
        rows.push(...page.items);
        cursor = page.next_cursor;
        count++;
      } while (count < pages && cursor !== null);
      this.rows = rows;
      this.savedAt = Date.now();
      this.next = cursor;
      this.pages = count;
      this.ready = true;
    } catch {
      if (generation === this.generation) this.failed = true;
    } finally {
      if (generation === this.generation) {
        this.loading = false;
        this.changed();
      }
    }
  }

  /** Follow the next cursor; earlier rows never move. */
  async more(): Promise<void> {
    if (this.loading || this.next === null || this.cache.disposed) return;
    const generation = this.generation;
    this.loading = true;
    this.failed = false;
    this.changed();
    try {
      const page = await this.fetch(this.next);
      if (generation !== this.generation) return;
      const known = new Set(this.rows.map(identity));
      this.rows = [
        ...this.rows,
        ...page.items.filter((row) => !known.has(identity(row))),
      ];
      this.next = page.next_cursor;
      this.pages++;
    } catch {
      if (generation === this.generation) this.moreFailed = this.failed = true;
    } finally {
      if (generation === this.generation) {
        this.loading = false;
        this.changed();
      }
    }
  }

  /** Retry the part that failed: the first page or the next one. */
  retry(): Promise<void> {
    return this.moreFailed ? this.more() : this.load(Math.max(1, this.pages));
  }

  private query(cursor: string | null) {
    return { resource: this.resource, filters: this.filters, cursor };
  }

  private fetch(cursor: string | null): Promise<CursorList<T>> {
    return this.cache.read(
      this.query(cursor),
      (signal) => this.read(cursor, CONSOLE_PAGE_SIZE, signal),
      this.lifetime.signal
    ).refresh;
  }
}

function identity(row: { id?: string; key?: string }): string {
  return row.id ?? row.key ?? '';
}

/** Read a count once per filter set, through the same cache. */
export function readCount<T>(
  cache: ConsoleReadCache,
  resource: string,
  filters: Filters,
  load: (signal: AbortSignal) => Promise<T>,
  signal: AbortSignal
): { hit?: T; savedAt?: number; refresh: Promise<T> } {
  const read = cache.read({ resource, filters }, load, signal);
  return {
    hit: read.hit?.value,
    savedAt: read.hit?.savedAt,
    refresh: read.refresh,
  };
}

/** Where a reader was on a grouped page, kept per scoped cache for Back. */
export interface PagePlace<State> {
  state: State;
  open: string | null;
  pages: number;
  focus: string | null;
  scroll: number;
}

export class PlaceMemory<State> {
  private readonly places = new WeakMap<ConsoleReadCache, PagePlace<State>>();
  get(cache: ConsoleReadCache): PagePlace<State> | undefined {
    return cache.disposed ? undefined : this.places.get(cache);
  }
  set(cache: ConsoleReadCache, place: PagePlace<State>): void {
    if (!cache.disposed) this.places.set(cache, place);
  }
}

/** The anchor of the focused element inside a page's shadow root. */
export function focusedAnchor(root: ShadowRoot | null): string | null {
  let active = root?.activeElement as HTMLElement | null | undefined;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement as HTMLElement;
  const host = active?.closest<HTMLElement>('[data-anchor]');
  return host?.dataset.anchor ?? null;
}

export function scrollerOf(element: Element): HTMLElement {
  let node: Node | null = element;
  while (node) {
    if (node instanceof HTMLElement) {
      const style = getComputedStyle(node);
      if (
        /(auto|scroll)/.test(style.overflowY) &&
        node.scrollHeight > node.clientHeight
      )
        return node;
    }
    node =
      node instanceof Element && node.assignedSlot
        ? node.assignedSlot
        : (node as Element).parentNode instanceof ShadowRoot
          ? ((node as Element).parentNode as ShadowRoot).host
          : (node.parentNode ?? null);
  }
  return document.scrollingElement as HTMLElement;
}

/** Counts under 1000 whole, larger ones compact, as the console prints them. */
export function formatCount(value: number): string {
  return value < 1000
    ? String(value)
    : new Intl.NumberFormat(undefined, {
        notation: 'compact',
        maximumFractionDigits: 1,
      }).format(value);
}

export function plural(value: number, one: string, many = one + 's'): string {
  return `${formatCount(value)} ${value === 1 ? one : many}`;
}

/** Estimated spend: two decimals, four under a cent, always labelled est. */
export function formatSpend(usd: number | null | undefined): string {
  if (usd === null || usd === undefined) return 'No price';
  const digits = usd > 0 && usd < 0.01 ? 4 : 2;
  return 'est. $' + usd.toFixed(digits);
}

export function chevron(open: boolean): TemplateResult {
  return html`<svg
    class="chevron"
    viewBox="0 0 16 16"
    width="16"
    height="16"
    aria-hidden="true"
  >
    <path
      d=${open ? 'M4 6l4 4 4-4' : 'M6 4l4 4-4 4'}
      fill="none"
      stroke="currentColor"
      stroke-width="1.5"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
  </svg>`;
}

export function searchIcon(): TemplateResult {
  return html`<svg
    viewBox="0 0 16 16"
    width="14"
    height="14"
    aria-hidden="true"
  >
    <circle
      cx="7"
      cy="7"
      r="4.5"
      fill="none"
      stroke="currentColor"
      stroke-width="1.5"
    />
    <path d="M10.5 10.5L14 14" stroke="currentColor" stroke-width="1.5" />
  </svg>`;
}

export function filterIcon(): TemplateResult {
  return html`<svg
    viewBox="0 0 16 16"
    width="14"
    height="14"
    aria-hidden="true"
  >
    <path
      d="M2 3h12l-4.5 5.5V13l-3-1.5v-3z"
      fill="none"
      stroke="currentColor"
      stroke-width="1.4"
      stroke-linejoin="round"
    />
  </svg>`;
}

/** Static collapsed rows while the first page loads, never a spinner. */
export function placeholderGroups(count = 6): TemplateResult {
  return html`<div class="card" aria-hidden="true">
    ${Array.from(
      { length: count },
      () =>
        html`<div class="group placeholder" data-skeleton-row>
          <span class="toggle"
            ><span class="grow"
              ><span class="stroke wide"></span
              ><span class="stroke"></span></span
            ><span class="right"><span class="stroke"></span></span
          ></span>
        </div>`
    )}
  </div>`;
}

/** Which row menu is open; focus moves into it and back to its trigger. */
export class MenuState {
  open: string | null = null;
  private trigger?: HTMLElement;
  private readonly outside = (event: Event): void => {
    if (!this.open) return;
    const inside = event
      .composedPath()
      .some(
        (node) =>
          node instanceof HTMLElement &&
          node.classList.contains('menu') &&
          node.dataset.anchor === 'menu:' + this.open
      );
    if (!inside) this.toggle(null, undefined, false);
  };

  constructor(private readonly host: LitElementLike) {}

  connect(): void {
    document.addEventListener('click', this.outside, true);
  }

  disconnect(): void {
    document.removeEventListener('click', this.outside, true);
  }

  toggle = (id: string | null, trigger?: HTMLElement, refocus = true): void => {
    if (id) {
      this.trigger = trigger;
      this.open = id;
      this.host.requestUpdate();
      void this.host.updateComplete.then(() =>
        this.host.renderRoot
          .querySelector<HTMLElement>('.menu-list [role=menuitem]')
          ?.focus()
      );
      return;
    }
    const back = this.trigger;
    this.open = null;
    this.trigger = undefined;
    this.host.requestUpdate();
    if (refocus)
      void this.host.updateComplete.then(() => {
        if (back?.isConnected) back.focus();
      });
  };
}

interface LitElementLike {
  requestUpdate(): void;
  readonly updateComplete: Promise<boolean>;
  readonly renderRoot: HTMLElement | DocumentFragment;
}

/** A row menu: one trigger, a short list of buttons or links, Escape closes. */
export interface MenuItem {
  label: string;
  href?: string;
  run?: () => void;
  danger?: boolean;
  disabled?: boolean;
  separated?: boolean;
}

export function rowMenu(
  id: string,
  label: string,
  items: readonly MenuItem[],
  open: boolean,
  toggle: (id: string | null, trigger?: HTMLElement) => void
): unknown {
  if (!items.length) return nothing;
  return html`<span class="menu" data-anchor=${'menu:' + id}>
    <button
      type="button"
      class="btn icon"
      aria-haspopup="menu"
      aria-expanded=${open}
      aria-label=${'More for ' + label}
      @click=${(event: Event) =>
        toggle(open ? null : id, event.currentTarget as HTMLElement)}
    >
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
        <circle cx="3.5" cy="8" r="1.3" fill="currentColor" />
        <circle cx="8" cy="8" r="1.3" fill="currentColor" />
        <circle cx="12.5" cy="8" r="1.3" fill="currentColor" />
      </svg>
    </button>
    ${
      open
        ? html`<div
            class="menu-list"
            role="menu"
            aria-label=${label}
            @keydown=${(event: KeyboardEvent) => {
              const entries = [
                ...(
                  event.currentTarget as HTMLElement
                ).querySelectorAll<HTMLElement>('[role=menuitem]'),
              ];
              const current = (
                event.target as HTMLElement
              ).closest<HTMLElement>('[role=menuitem]');
              const at = current ? entries.indexOf(current) : -1;
              if (event.key === 'Escape') {
                event.preventDefault();
                toggle(null);
              } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                const step = event.key === 'ArrowDown' ? 1 : -1;
                entries[(at + step + entries.length) % entries.length]?.focus();
              }
            }}
          >
            ${items.map((item) =>
              item.href
                ? html`<a
                    role="menuitem"
                    class=${item.separated ? 'separated' : ''}
                    href=${item.href}
                    >${item.label}</a
                  >`
                : html`<button
                    type="button"
                    role="menuitem"
                    class=${[
                      item.danger ? 'danger' : '',
                      item.separated ? 'separated' : '',
                    ].join(' ')}
                    ?disabled=${item.disabled}
                    @click=${() => {
                      toggle(null);
                      item.run?.();
                    }}
                  >
                    ${item.label}
                  </button>`
            )}
          </div>`
        : nothing
    }
  </span>`;
}

/** The frame, toolbar, group rows and member rows of the grouped pages. */
export const groupedStyles = [
  unsafeCSS(consoleStyles),
  css`
    :host {
      display: block;
      min-width: 0;
      font-size: var(--console-text-body);
      color: var(--console-body-color);
      --hit: 32px;
    }
    .page-head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: var(--sl-spacing-medium);
      margin-bottom: var(--sl-spacing-large);
    }
    h1 {
      margin: 0;
      font-size: var(--console-text-h1);
      font-weight: 600;
      line-height: 1.25;
    }
    h1[tabindex='-1']:focus {
      outline: none;
    }
    .sentence {
      margin: var(--sl-spacing-x-small) 0 0;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
      min-height: 1.25rem;
    }
    .head-actions,
    .tools,
    .bulk-bar,
    .chips {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    .tabs {
      display: flex;
      gap: 1.375rem;
      border-bottom: 1px solid var(--console-hairline);
      margin-bottom: var(--sl-spacing-medium);
    }
    .tabs a,
    .tabs button {
      display: inline-flex;
      align-items: center;
      min-height: var(--hit);
      padding: 0 0 2px;
      margin-bottom: -1px;
      border: none;
      border-bottom: 2px solid transparent;
      background: none;
      color: var(--console-meta-color);
      font: inherit;
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
    }
    .tabs [aria-current='page'],
    .tabs [aria-selected='true'] {
      color: var(--console-body-color);
      border-bottom-color: var(--console-action);
    }
    .tools {
      margin-bottom: var(--sl-spacing-medium);
    }
    .search {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      flex: 0 1 29rem;
      min-width: 12rem;
      min-height: var(--hit);
      box-sizing: border-box;
      padding: 0 var(--sl-spacing-small);
      border: 1px solid var(--console-button-border);
      border-radius: var(--sl-border-radius-medium);
      color: var(--console-meta-color);
    }
    .search input {
      flex: 1;
      min-width: 0;
      border: none;
      background: none;
      color: var(--console-body-color);
      font: inherit;
      outline: none;
      min-height: calc(var(--hit) - 2px);
    }
    .search:focus-within {
      outline: 2px solid var(--console-action);
      outline-offset: 1px;
    }
    .count {
      margin-inline-start: auto;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }
    .btn,
    select.btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: var(--sl-spacing-x-small);
      min-height: var(--hit);
      min-width: var(--hit);
      box-sizing: border-box;
      padding: 0 var(--sl-spacing-small);
      border: 1px solid var(--console-button-border);
      border-radius: var(--sl-border-radius-medium);
      background: var(--console-button-face);
      color: inherit;
      font: inherit;
      font-size: var(--console-text-meta);
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
      white-space: nowrap;
    }
    .btn:hover {
      background: var(--console-button-face-hover);
      text-decoration: none;
    }
    .btn[disabled],
    .btn[aria-disabled='true'] {
      opacity: 0.55;
      cursor: default;
    }
    .btn.primary {
      background: var(--console-action);
      border-color: var(--console-action);
      color: var(--sl-color-neutral-0);
    }
    .btn.text {
      border-color: transparent;
      background: none;
      color: var(--console-link-color);
    }
    .btn.icon {
      padding: 0;
      border-color: transparent;
      background: none;
      color: var(--console-meta-color);
    }
    .head-actions .btn {
      font-size: var(--console-text-meta);
      min-height: max(var(--hit), 2rem);
      padding-inline: var(--sl-spacing-medium);
    }
    .card {
      background: var(--console-surface);
      border: var(--console-card-border);
      border-radius: var(--console-card-radius, var(--sl-border-radius-large));
      box-shadow: var(--console-card-shadow);
      overflow: clip;
    }
    .block + .block,
    .card > [role='listitem'] + [role='listitem'] {
      border-top: 1px solid var(--console-hairline);
    }
    .group {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      padding-inline-end: 1.125rem;
    }
    .group > .toggle {
      flex: 1;
      min-width: 0;
      display: flex;
      align-items: center;
      gap: 0.75rem;
      min-height: 4.25rem;
      padding: 0.625rem 1.125rem;
      border: none;
      background: none;
      color: inherit;
      font: inherit;
      text-align: left;
      cursor: pointer;
    }
    .group:hover {
      background: var(--console-hover-tint);
    }
    .group.placeholder:hover {
      background: none;
    }
    .group .toggle:focus-visible {
      outline-offset: -2px;
    }
    .chevron {
      flex: none;
      color: var(--console-meta-color);
    }
    .grow {
      flex: 1;
      min-width: 0;
    }
    .name {
      font-weight: 600;
      overflow-wrap: anywhere;
    }
    .meta {
      display: block;
      margin-top: 3px;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
      overflow-wrap: anywhere;
    }
    .right {
      text-align: right;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .right .meta {
      overflow-wrap: normal;
    }
    sl-badge.chip {
      vertical-align: 1px;
      margin-inline-start: var(--sl-spacing-2x-small);
    }
    .members {
      border-top: 1px solid var(--console-hairline);
    }
    .member {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      min-height: 3rem;
      padding: 0.5rem 1.125rem 0.5rem 3.125rem;
      border-top: 1px solid var(--console-hairline);
      content-visibility: auto;
      contain-intrinsic-size: auto 3.25rem;
    }
    /* Paint containment clips menus. Only the open row needs to paint
       outside its bounds. Keep offscreen rows skippable. */
    .member:has(.menu-list) {
      content-visibility: visible;
      contain: none;
      position: relative;
      z-index: 6;
    }
    .card:has(.menu-list) {
      overflow: visible;
    }
    .member:first-child {
      border-top: none;
    }
    .member .facts {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-medium);
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .member .facts > * {
      min-width: 0;
    }
    .member input[type='checkbox'],
    .group input[type='checkbox'] {
      width: 1rem;
      height: 1rem;
      margin: 0;
      accent-color: var(--console-action);
    }
    .check {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: var(--hit);
      min-height: var(--hit);
      margin-inline-start: calc(var(--hit) / -2 - 0.75rem);
      cursor: pointer;
    }
    .group-tools,
    .more-row {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      padding: 0.5rem 1.125rem 0.5rem 3.125rem;
      border-top: 1px solid var(--console-hairline);
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .group-tools .count {
      margin-inline-start: 0;
    }
    .group-tools .grow + .btn {
      margin-inline-start: auto;
    }
    .notice {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
      margin-bottom: var(--sl-spacing-medium);
      font-size: var(--console-text-meta);
    }
    .notice.member-notice,
    .notice.inline {
      margin: 0;
      padding: 0.5rem 1.125rem 0.5rem 3.125rem;
      border-top: 1px solid var(--console-hairline);
    }
    .empty {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: var(--sl-spacing-small);
      padding: var(--sl-spacing-large) 1.125rem;
      color: var(--console-meta-color);
    }
    .bulk-bar {
      margin-bottom: var(--sl-spacing-small);
    }
    .bulk-bar .spacer {
      flex: 1;
    }
    .filters {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr));
      gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      margin-bottom: var(--sl-spacing-medium);
      padding: var(--sl-spacing-medium) 1.125rem;
      background: var(--console-surface);
      border-radius: var(--console-card-radius, var(--sl-border-radius-large));
    }
    .filters label,
    .field {
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .filters label.inline {
      flex-direction: row;
      align-items: center;
      min-height: var(--hit);
    }
    .filters select,
    .filters input:not([type='checkbox']) {
      min-height: var(--hit);
      box-sizing: border-box;
      padding: 0 var(--sl-spacing-x-small);
      border: 1px solid var(--console-button-border);
      border-radius: var(--sl-border-radius-medium);
      background: var(--console-button-face);
      color: var(--console-body-color);
      font: inherit;
    }
    .filters .filter-actions {
      display: flex;
      align-items: flex-end;
      gap: var(--sl-spacing-small);
    }
    .menu {
      position: relative;
      display: inline-flex;
    }
    .menu-list {
      position: absolute;
      top: calc(100% + 4px);
      right: 0;
      z-index: 5;
      display: flex;
      flex-direction: column;
      min-width: 11rem;
      padding: 4px;
      background: var(--console-surface-raised, var(--console-surface));
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      box-shadow: var(--sl-shadow-medium);
    }
    .menu-list [role='menuitem'] {
      display: flex;
      align-items: center;
      min-height: var(--hit);
      padding: 0 var(--sl-spacing-small);
      border: none;
      border-radius: var(--sl-border-radius-small);
      background: none;
      color: var(--console-body-color);
      font: inherit;
      text-align: left;
      cursor: pointer;
      white-space: nowrap;
    }
    .menu-list [role='menuitem']:hover {
      background: var(--console-hover-tint);
      text-decoration: none;
    }
    .menu-list .danger {
      color: var(--sl-color-danger-700);
    }
    .menu-list .separated {
      margin-top: 4px;
      border-top: 1px solid var(--console-hairline);
      border-radius: 0;
    }
    .stroke {
      display: inline-block;
      width: 10ch;
      height: 0.75em;
      background: var(--console-hairline);
      border-radius: var(--sl-border-radius-small);
    }
    .stroke.wide {
      display: block;
      width: 16ch;
      margin-bottom: 6px;
    }
    .visually-hidden {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip: rect(0 0 0 0);
      white-space: nowrap;
    }
    @media (max-width: 1023px) {
      .member .facts .wide-only {
        display: none;
      }
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host {
        --hit: 44px;
      }
    }
    @media (max-width: 767px) {
      .page-head {
        flex-direction: column;
        align-items: flex-start;
        margin-bottom: var(--sl-spacing-medium);
      }
      .search {
        flex-basis: 100%;
      }
      .group {
        padding-inline-end: 0.75rem;
        flex-wrap: wrap;
      }
      .group > .toggle {
        padding: 0.625rem 0.75rem;
        gap: 0.5rem;
      }
      .member {
        flex-wrap: wrap;
        padding-left: 2.25rem;
        padding-right: 0.75rem;
      }
      .member .grow {
        flex-basis: calc(100% - 3.5rem);
      }
      .member .facts {
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        white-space: normal;
      }
      .member .facts .medium-up {
        display: none;
      }
      .group-tools,
      .more-row,
      .notice.member-notice,
      .notice.inline {
        padding-left: 2.25rem;
        padding-right: 0.75rem;
        flex-wrap: wrap;
      }
      .check {
        margin-inline-start: -0.75rem;
      }
    }
  `,
  reducedMotionStyles,
];
