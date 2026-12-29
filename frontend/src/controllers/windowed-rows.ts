import type {
  LitElement,
  ReactiveController,
  ReactiveControllerHost,
} from 'lit';
import { RunWindow } from '../views/authed/run-window';

/** A list this short is drawn whole: windowing it would save nothing. */
export const WINDOW_FROM = 50;

export interface WindowedRowsOptions {
  /** The element whose children are the rows. */
  container: () => HTMLElement | null;
  /** Rows kept drawn on each side of the screen. */
  overscan: number;
  /** A row's height before any row has been measured, in pixels. */
  estimate: number;
  /** What stands in for the rows that are not drawn. */
  spacer: (height: number) => unknown;
  /** Set for a CSS grid, where one row holds as many items as fit across. */
  grid?: boolean;
}

/**
 * Draws only the rows near the screen of a list that scrolls with its page.
 *
 * The page keeps its own scrollbar: undrawn rows leave a spacer of their
 * height, measured once they have been drawn and estimated before that. The
 * item that has focus stays drawn wherever the page scrolls, so its focus is
 * not lost.
 *
 * Every item needs `data-selection-id`, and the first item of each row
 * `data-window` with the key `render` hands to it.
 */
export class WindowedRows implements ReactiveController {
  private readonly rows: RunWindow;
  private keys: string[] = [];
  /** The row each item is in. */
  private rowOf = new Map<string, string>();
  private columns = 1;
  private width = 0;
  private hostWidth = 0;
  private frame = 0;
  private learned?: number;
  private revealed: string | null = null;
  private focused: HTMLElement | null = null;
  private scroller: HTMLElement | null = null;
  private lifetime?: AbortController;
  private resize?: ResizeObserver;

  constructor(
    private readonly host: ReactiveControllerHost & LitElement,
    private readonly options: WindowedRowsOptions
  ) {
    this.rows = new RunWindow(options.overscan, options.spacer);
    host.addController(this);
  }

  /** Whether the last render left rows out. */
  get windowed(): boolean {
    return !this.rows.whole;
  }

  hostConnected(): void {
    this.lifetime = new AbortController();
    const { signal } = this.lifetime;
    window.addEventListener('scroll', this.measure, { passive: true, signal });
    window.addEventListener('resize', this.measure, { passive: true, signal });
    // Drawing other rows resizes the host, which an observer must not do to
    // itself, so a new width is taken up in the next frame.
    this.resize = new ResizeObserver(([entry]) => {
      if (Math.round(entry.contentRect.width) !== this.hostWidth)
        this.measureSoon();
      this.hostWidth = Math.round(entry.contentRect.width);
    });
    this.resize.observe(this.host);
  }

  hostDisconnected(): void {
    this.lifetime?.abort();
    this.resize?.disconnect();
    this.scroller?.removeEventListener('scroll', this.measure);
    this.scroller = null;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
  }

  hostUpdate(): void {
    this.focused = this.deepFocus();
  }

  hostUpdated(): void {
    // Lit can move a row that stays drawn, which drops its focus.
    const focused = this.focused;
    this.focused = null;
    if (focused?.isConnected && !this.deepFocus())
      focused.focus({ preventScroll: true });
    this.measureSoon();
  }

  render<T>(
    items: readonly T[],
    idOf: (item: T) => string,
    render: (items: T[], key: string, index: number) => unknown
  ): unknown {
    this.rows.whole = items.length <= WINDOW_FROM;
    const rows: { key: string; items: T[]; index: number }[] = [];
    this.rowOf.clear();
    for (let i = 0; i < items.length; i += this.columns) {
      const row = items.slice(i, i + this.columns);
      const key = idOf(row[0]);
      rows.push({ key, items: row, index: i });
      for (const item of row) this.rowOf.set(idOf(item), key);
    }
    this.keys = rows.map((row) => row.key);
    const active = this.activeItem();
    return this.rows.render(
      rows,
      (row) => row.key,
      this.estimate,
      [active, this.revealed].map((id) =>
        id === null ? null : (this.rowOf.get(id) ?? null)
      ),
      (row) => render(row.items, row.key, row.index)
    );
  }

  /** Draws one item wherever it is in the list, and returns its element. */
  async reveal(id: string): Promise<HTMLElement | null> {
    this.revealed = id;
    this.host.requestUpdate();
    await this.host.updateComplete;
    const element = this.element(id);
    this.revealed = null;
    return element;
  }

  /** The first item on the screen and where it starts, in pixels. */
  anchor(): { id: string; offset: number } | null {
    const top = this.viewTop();
    for (const item of this.items()) {
      const rect = item.getBoundingClientRect();
      if (rect.bottom > top)
        return { id: item.dataset.selectionId!, offset: rect.top - top };
    }
    return null;
  }

  /**
   * Scrolls so that an item sits where `anchor` found it. Rows drawn on the
   * way can differ from their estimate, so by default it looks again. Pass
   * one try where the reader may be scrolling, or it would pull them back.
   */
  async restore(
    anchor: { id: string; offset: number },
    tries = 3
  ): Promise<void> {
    const scroller = this.scroller;
    for (let i = 0; scroller && i < tries; i++) {
      const item = await this.reveal(anchor.id);
      if (!item) return;
      const off =
        item.getBoundingClientRect().top - this.viewTop() - anchor.offset;
      if (Math.abs(off) < 1) return;
      scroller.scrollTop += off;
      this.measure();
      await new Promise(requestAnimationFrame);
    }
  }

  private get estimate(): number {
    return this.learned ?? this.options.estimate;
  }

  /**
   * Measures before the next paint. The elements inside a new row render
   * after the host does, so its height right after an update is not final.
   */
  private measureSoon(): void {
    this.frame ||= requestAnimationFrame(() => {
      this.frame = 0;
      this.measure();
    });
  }

  private readonly measure = (): void => {
    const container = this.options.container();
    if (!this.host.isConnected || !container) return;
    if (!this.scroller?.isConnected) {
      this.scroller?.removeEventListener('scroll', this.measure);
      this.scroller = scrollPort(this.host);
      this.scroller.addEventListener('scroll', this.measure, {
        passive: true,
      });
    }
    // clientWidth is 0 for a table section in some browsers.
    const width = Math.round(container.getBoundingClientRect().width);
    if (!width) return;
    if (width !== this.width) {
      // Text wraps differently and a grid fits other numbers across, so
      // nothing measured at the old width still holds.
      this.width = width;
      this.rows.clear();
      this.learned = undefined;
      if (this.options.grid) {
        const style = getComputedStyle(container);
        const columns = style.gridTemplateColumns.split(' ').length;
        this.rows.gap = parseFloat(style.rowGap) || 0;
        if (columns !== this.columns) {
          // The drawn rows are still split for the old width.
          this.columns = columns;
          this.host.requestUpdate();
          return;
        }
      }
    }
    if (this.learned === undefined) {
      // Kept for this width: a moving average would resize the spacer above
      // the screen, and with it what the person is looking at.
      const drawn = [...container.querySelectorAll(':scope > [data-window]')];
      if (drawn.length)
        this.learned =
          drawn.reduce(
            (sum, row) => sum + row.getBoundingClientRect().height,
            0
          ) / drawn.length;
    }
    const { range } = this.rows;
    this.rows.measure(container, this.keys, this.estimate);
    if (range !== this.rows.range && !this.rows.whole)
      this.host.requestUpdate();
  };

  private items(): HTMLElement[] {
    return [
      ...(this.options
        .container()
        ?.querySelectorAll<HTMLElement>(':scope > [data-selection-id]') ?? []),
    ];
  }

  private element(id: string): HTMLElement | null {
    return this.items().find((item) => item.dataset.selectionId === id) ?? null;
  }

  private viewTop(): number {
    return this.scroller ? viewOf(this.scroller).top : 0;
  }

  private active(): Element | null {
    const container = this.options.container();
    const root = container?.getRootNode() as Document | ShadowRoot | undefined;
    const active = root?.activeElement ?? null;
    return active && container!.contains(active) ? active : null;
  }

  private activeItem(): string | null {
    return (
      this.active()?.closest<HTMLElement>('[data-selection-id]')?.dataset
        .selectionId ?? null
    );
  }

  private deepFocus(): HTMLElement | null {
    let active = this.active();
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    return active as HTMLElement | null;
  }
}

/** The element that scrolls the page a view is in. */
export function scrollPort(element: Element): HTMLElement {
  for (let node: Node | null = element; node;) {
    if (
      node instanceof HTMLElement &&
      /auto|scroll/.test(getComputedStyle(node).overflowY)
    )
      return node;
    node =
      (node instanceof Element && node.assignedSlot) ||
      (node.parentNode instanceof ShadowRoot
        ? node.parentNode.host
        : node.parentNode);
  }
  return document.scrollingElement as HTMLElement;
}

/** Where the part of the page that a scroll port shows starts and ends. */
export function viewOf(port: HTMLElement): { top: number; bottom: number } {
  if (port === document.scrollingElement)
    return { top: 0, bottom: window.innerHeight };
  const { top, bottom } = port.getBoundingClientRect();
  return { top, bottom };
}
