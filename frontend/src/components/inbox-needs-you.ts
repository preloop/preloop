import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  INBOX_CHANGED_EVENT,
  INBOX_COUNT_EVENT,
  INBOX_KINDS,
  InboxCountEvent,
  inboxBadge,
  inboxCountKey,
  readInboxCounts,
  readInboxPage,
  type InboxRow,
  type InboxCounts,
} from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { Router } from '../router';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import './inbox-access';
import { timeLeft } from './inbox-decision';
import './inbox-discovery';
import { isOld } from './inbox-notice';

/** Home shows this many items open; above it, the first ones and the total. */
export const NEEDS_YOU_LIMIT = 3;

const SHAPES = ['agent', 'decision', 'ruled', 'discovery', 'notice'];

/**
 * Where the shapes of the last visit's rows are kept, per person, account
 * and scope. Only the shape names are stored: no titles, ids or facts.
 */
function shapesKey(cache: ConsoleReadCache | undefined): string | undefined {
  const scope = cache?.scope;
  if (!scope) return;
  return `preloop.console.home.needs-you:${scope.effectivePerson ?? ''}:${scope.account ?? ''}:${scope.scope ?? ''}`;
}

/** The saved shapes of the last visit, or undefined when none are usable. */
export function savedShapes(
  cache: ConsoleReadCache | undefined
): string[] | undefined {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (
      Array.isArray(raw) &&
      raw.length <= NEEDS_YOU_LIMIT &&
      raw.every((s) => SHAPES.includes(s))
    )
      return raw as string[];
  } catch {
    /* A broken entry is the same as none. */
  }
  return;
}

/**
 * The measured rows of the last visit: the strip's width and each row's
 * shape and height to a tenth of a pixel. No titles, ids or facts.
 */
export interface SavedSizes {
  w: number;
  rows: [string, number][];
}

/** The saved row heights of the last visit, or undefined when unusable. */
export function savedSizes(
  cache: ConsoleReadCache | undefined
): SavedSizes | undefined {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    const raw = JSON.parse(
      localStorage.getItem(`${key}:size`) ?? 'null'
    ) as SavedSizes | null;
    if (
      raw &&
      Number.isInteger(raw.w) &&
      raw.w > 0 &&
      Array.isArray(raw.rows) &&
      raw.rows.length <= NEEDS_YOU_LIMIT &&
      raw.rows.every(
        (r) =>
          Array.isArray(r) &&
          SHAPES.includes(r[0]) &&
          Number.isFinite(r[1]) &&
          r[1] > 0 &&
          r[1] < 2000
      )
    )
      return raw;
  } catch {
    /* A broken entry is the same as none. */
  }
  return;
}

function saveSizes(cache: ConsoleReadCache | undefined, sizes: SavedSizes) {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    localStorage.setItem(`${key}:size`, JSON.stringify(sizes));
  } catch {
    /* Storage full or refused: the next visit falls back to the shapes. */
  }
}

function saveShapes(cache: ConsoleReadCache | undefined, shapes: string[]) {
  const key = shapesKey(cache);
  if (!key) return;
  try {
    // Nothing waiting or access ended: no measurement outlives the rows.
    if (!shapes.length) localStorage.removeItem(`${key}:size`);
    localStorage.setItem(key, JSON.stringify(shapes));
  } catch {
    /* Storage full or refused: the next visit falls back to the count. */
  }
}

/** "3 waiting" or "3 of 7 waiting", as the strip heads its items. */
export function needsYouLabel(shown: number, total: number): string {
  return shown < total ? `${shown} of ${total} waiting` : `${total} waiting`;
}

/** Placeholder rows while the routed count is still unknown. */
const UNKNOWN_SHAPES = ['agent', 'agent', 'agent'];

/**
 * Needs you on Home: one amber strip with up to three routed items open.
 *
 * Reads the same routed queue and count as Inbox and the badge, so a
 * decision here updates all three. Nothing renders at zero: no strip and
 * no counter saying zero.
 */
@customElement('inbox-needs-you')
export class InboxNeedsYou extends LitElement {
  @state() private rows: InboxRow[] = [];
  @state() private shapes: string[] | undefined;
  @state() private total = 0;
  @state() private partial = false;
  @state() private loaded = false;
  @state() private failed = false;
  /** The last visit's measured rows, used only at the same strip width. */
  private sizes?: SavedSizes;
  private fit = false;
  private observer?: ResizeObserver;
  private abort?: AbortController;
  /** The shapes came from the ordered page, not a guess. */
  private pageShapes = false;
  private cache?: ConsoleReadCache;
  private unbind?: () => void;
  private clear = (): void => {
    this.abort?.abort();
    this.rows = [];
    // Nothing to reserve once the session or access ends: hide, rather
    // than hold a placeholder no read will fill.
    this.shapes = [];
    this.sizes = undefined;
    this.pageShapes = false;
    this.total = 0;
    this.loaded = false;
  };
  private readonly reload = () => {
    if (this.cache?.disposed) return;
    this.cache?.invalidate('console.home.inbox');
    void this.load();
  };
  private readonly onCount = (event: Event) => {
    const count = (event as CustomEvent<number>).detail;
    if (typeof count === 'number' && this.loaded) {
      this.total = count;
      this.partial = event instanceof InboxCountEvent && event.partial;
    }
  };

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        container-type: inline-size;
      }
      :host([hidden]) {
        display: none;
      }
      /* The slim header is the only amber on Home: a small dot, the name,
         the routed count inline and View all. The rows below are neutral. */
      header {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 2.125rem;
        box-sizing: border-box;
        padding: 0 var(--sl-spacing-medium);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 8%,
          var(--console-surface)
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        border-radius: var(--sl-border-radius-large);
        font-size: var(--console-text-meta);
      }
      .dot {
        flex: none;
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-warning-500);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-meta);
        font-weight: 600;
      }
      .count {
        color: var(--console-meta-color);
        font-variant-numeric: tabular-nums;
      }
      header a {
        margin-inline-start: auto;
      }
      a {
        color: var(--console-link-color);
      }
      .rows {
        margin-top: 6px;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      article {
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      article + article {
        border-top: 1px solid var(--console-hairline);
      }
      article.notice {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        align-items: center;
        gap: 0 var(--sl-spacing-medium);
        min-height: 44px;
        box-sizing: border-box;
      }
      .notice .title {
        margin: 0;
      }
      .reserved .notice span.act {
        height: 1em;
        margin: 0;
      }
      @media (min-width: 768px) {
        .reserved article.notice {
          grid-template-columns: minmax(0, 1fr) auto;
          min-height: 44px;
        }
        .reserved .notice span.short {
          margin: 0;
        }
        .reserved .notice span.act {
          grid-column: 2;
          grid-row: 1;
        }
      }
      /* Allow for the rule explanation when it accompanies a request. */
      .reserved article.ruled {
        padding-block-end: calc(
          var(--sl-spacing-small) + 2 * var(--console-text-meta) * 1.45
        );
      }
      /* An agent notice: title and links on one line, one meta sentence. */
      .reserved article.agent span.line {
        width: 70%;
        height: calc(var(--console-text-meta) * 1.25);
      }
      @container (min-width: 36rem) {
        .reserved article.agent {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-medium);
        }
        .reserved article.agent span.act {
          grid-column: 2;
          grid-row: 1;
          height: calc(var(--console-text-body) * 1.4);
          border-block: 0.3em solid transparent;
          margin-top: 0;
        }
      }
      @media (max-width: 767px) {
        .reserved article.ruled {
          padding-block-end: calc(
            var(--sl-spacing-small) + 5 * var(--console-text-meta) * 1.45
          );
        }
        /* A discovery: title, three lines of facts, then its 44 px links. */
        article.discovery {
          padding-bottom: 0;
        }
        .reserved article.discovery span.act {
          margin-top: 0;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
        header {
          min-height: 46px;
        }
      }
      @media (max-width: 767px) {
        article.notice {
          grid-template-columns: minmax(0, 1fr);
          padding-bottom: 0;
        }
        /* The 44 px link line already carries the space below the row. */
        article.agent {
          padding-bottom: 0;
        }
        .reserved article.agent span.act {
          margin-top: 0;
        }
        .reserved .notice span.short {
          margin-bottom: 0;
        }
        /* Keep the count or time on its own line in the phone column. */
        @container (max-width: 24rem) {
          .notice .title time {
            flex-basis: 100%;
          }
          .reserved .notice span.short {
            margin-bottom: var(--console-text-meta);
          }
        }
        .reserved .notice span.act {
          height: 44px;
          border-block: 16px solid transparent;
        }
      }
      .title {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        column-gap: var(--sl-spacing-small);
        margin: 0 0 2px;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body);
        line-height: 1.4;
      }
      .title strong {
        font-weight: 600;
        min-width: 0;
      }
      .title time {
        font-size: var(--console-text-meta);
        line-height: 1;
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      /* Loading rows take the shape of a decision: a title, two lines of
         facts and, on wide, the actions on the right. */
      .reserved article {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
      }
      /* Each bar fills the line box of the text it stands for, so a row
         keeps its height when the facts arrive. */
      .reserved span {
        display: block;
        box-sizing: border-box;
        border-block: 0.3em solid transparent;
        background: var(--sl-color-neutral-100) padding-box;
        border-radius: var(--sl-border-radius-medium);
      }
      .reserved span.short {
        width: 55%;
        height: calc(var(--console-text-body) * 1.4);
        margin-bottom: 2px;
      }
      .reserved span.line {
        width: 85%;
        height: calc(var(--console-text-meta) * 1.45);
      }
      .reserved span.line + span.line {
        margin-top: 2px;
      }
      /* A discovery's facts are one wrapping paragraph: no space between
         its lines, so none between the bars that stand for them. */
      .reserved article.discovery span.line + span.line {
        margin-top: 0;
      }
      /* Below the wide row a discovery's facts wrap onto a third line. */
      @container (min-width: 52rem) {
        .reserved span.wrap {
          display: none;
        }
      }
      .reserved span.act {
        border: 0;
        height: var(--sl-input-height-small);
        width: 9rem;
        margin-top: var(--sl-spacing-x-small);
      }
      @container (min-width: 52rem) {
        .reserved article {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-large);
        }
        .reserved span.act {
          grid-column: 2;
          grid-row: 1 / span 3;
          align-self: center;
          margin-top: 0;
        }
      }
      /* Discovery links move beside the facts earlier than decisions. */
      @container (min-width: 40rem) {
        .reserved article.discovery {
          grid-template-columns: minmax(0, 1fr) auto;
          column-gap: var(--sl-spacing-large);
        }
        .reserved article.discovery span.act {
          grid-column: 2;
          grid-row: 1 / span 3;
          align-self: center;
          margin-top: 0;
        }
      }
      @media (max-width: 767px) {
        article {
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        }
        .reserved span.act {
          height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.cache = currentConsoleSession()?.cache;
    this.unbind = this.cache?.onDispose(this.clear);
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener(INBOX_COUNT_EVENT, this.onCount);
    this.shapes = this.cache?.disposed ? [] : savedShapes(this.cache);
    this.sizes = this.cache?.disposed ? undefined : savedSizes(this.cache);
    this.observer = new ResizeObserver(() => this.measure());
    this.observer.observe(this);
    this.pageShapes = false;
    const counts = this.cache?.peek<InboxCounts>(inboxCountKey({}))?.value;
    if (counts) this.reserve(counts);
    void this.load();
  }

  // Use only sizes for the first paint. The ordered page supplies actual rows.
  private reserve(counts: InboxCounts): void {
    if (this.loaded || counts.partial) return;
    const n = Math.min(NEEDS_YOU_LIMIT, Math.max(0, counts.waiting));
    if (this.shapes) {
      // The last visit's shapes, fitted to the number now waiting.
      if (this.shapes.length !== n && !this.pageShapes)
        this.shapes = Array.from(
          { length: n },
          (_, i) =>
            this.shapes?.[i] ??
            this.shapes?.[this.shapes.length - 1] ??
            'decision'
        );
      return;
    }
    // Failures include setup, agent and flow notices. Reserve two lines
    // until the ordered page tells us the exact type of each advisory.
    const sizes: Record<string, string> = {
      approvals: 'ruled',
      limits: 'notice',
      failures: 'agent',
      discoveries: 'discovery',
    };
    const estimate: string[] = [];
    for (const [kind] of INBOX_KINDS) {
      const count = counts.by_kind?.[kind] ?? 0;
      for (let i = 0; i < count && estimate.length < n; i++)
        estimate.push(sizes[kind] ?? 'decision');
    }
    while (estimate.length < n) estimate.push('decision');
    this.shapes = estimate;
  }

  private shape(row: InboxRow): string {
    if (row.kind === 'approvals' && row.evidence.rule) return 'ruled';
    if (row.kind === 'discoveries') return 'discovery';
    if (row.evidence.source === 'agent') return 'agent';
    return ['approvals', 'questions', 'access'].includes(row.kind) ||
      row.evidence.source === 'mcp'
      ? 'decision'
      : 'notice';
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbind?.();
    this.observer?.disconnect();
    this.clear();
    window.removeEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.removeEventListener(INBOX_COUNT_EVENT, this.onCount);
    this.abort?.abort();
  }

  /** Read the first routed items in Inbox order and the routed count. */
  async load(): Promise<void> {
    this.abort?.abort();
    const controller = new AbortController();
    this.abort = controller;
    try {
      const cache = this.cache;
      if (cache?.disposed) return;
      const read = async (signal: AbortSignal) => {
        try {
          return await readBoth(signal);
        } catch (error) {
          // Refused access ends the cache before this catch returns: forget
          // the saved shapes so a person who lost access gets no placeholder.
          const status = (error as { status?: number }).status;
          if (status === 401 || status === 403) saveShapes(cache, []);
          throw error;
        }
      };
      const readBoth = async (signal: AbortSignal) => {
        const [page, counts] = await Promise.all([
          readInboxPage({ state: 'waiting' }, null, 10, signal).then((page) => {
            if (!controller.signal.aborted && !this.loaded) {
              this.shapes = page.items
                .filter((row) => row.eligible)
                .slice(0, NEEDS_YOU_LIMIT)
                .map((row) => this.shape(row));
              this.pageShapes = true;
              // The shell usually holds the routed count already: show the
              // rows now instead of waiting for a second count read.
              const badge = inboxBadge(cache);
              if (badge && !cache?.disposed)
                this.show(
                  page.items
                    .filter((row) => row.eligible)
                    .slice(0, NEEDS_YOU_LIMIT),
                  badge
                );
            }
            return page;
          }),
          readInboxCounts({}, signal, cache).then((counts) => {
            if (!controller.signal.aborted) this.reserve(counts);
            return counts;
          }),
        ]);
        return {
          rows: page.items
            .filter((row) => row.eligible)
            .slice(0, NEEDS_YOU_LIMIT),
          waiting: counts.waiting,
          partial: !!counts.partial,
        };
      };
      const show = (value: Awaited<ReturnType<typeof read>>) => {
        if (controller.signal.aborted || cache?.disposed) return;
        this.show(value.rows, inboxBadge(cache) ?? value);
      };
      const result = cache?.read(
        { resource: 'console.home.inbox' },
        read,
        controller.signal
      );
      if (result?.hit) show(result.hit.value);
      show(await (result?.refresh ?? read(controller.signal)));
    } catch (error) {
      if (controller.signal.aborted) return;
      this.failed = true;
      const status = (error as { status?: number }).status;
      if (!controller.signal.aborted && (status === 401 || status === 403))
        this.clear();
    }
  }

  private show(
    rows: InboxRow[],
    badge: { waiting: number; partial?: boolean }
  ): void {
    this.rows = rows;
    this.total = badge.waiting;
    this.partial = !!badge.partial;
    this.failed = false;
    this.loaded = true;
    saveShapes(
      this.cache,
      badge.waiting > 0 ? rows.map((row) => this.shape(row)) : []
    );
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (
      (changed.has('loaded') ||
        changed.has('failed') ||
        changed.has('total') ||
        changed.has('rows')) &&
      (this.loaded || this.failed)
    )
      this.dispatchEvent(new Event('inbox-ready'));
    if (changed.has('rows') && this.loaded) this.measure();
  }

  private body(row: InboxRow): unknown {
    switch (row.kind) {
      case 'approvals':
      case 'questions':
        return html`<inbox-decision compact .row=${row}></inbox-decision>`;
      case 'access':
        return html`<inbox-access
          .row=${row}
          @inbox-access-decide=${(
            event: CustomEvent<{ requestId: string; approved: boolean }>
          ) => {
            Router.go(
              '/console/people/access?request=' +
                encodeURIComponent(event.detail.requestId) +
                (event.detail.approved ? '' : '&decline=1')
            );
          }}
        ></inbox-access>`;
      case 'discoveries':
        return html`<inbox-discovery compact .row=${row}></inbox-discovery>`;
      default:
        if (row.evidence.source === 'mcp')
          return html`<inbox-notice
            compact
            .row=${row}
            .permissions=${currentConsoleSession()?.permissions}
          ></inbox-notice>`;
        return html`<a
          href=${`/console/inbox?item=${encodeURIComponent(row.id)}`}
          >${row.detail || 'Open in Inbox'}</a
        >`;
    }
  }

  /** Time left before a deadline, or how long the item has waited. */
  private when(row: InboxRow): unknown {
    const requests = row.evidence.requests;
    if (row.evidence.price_gap && typeof requests === 'number') {
      const fact = `${requests.toLocaleString()} unpriced ${requests === 1 ? 'request' : 'requests'}`;
      return html`<time
        datetime=${row.requested_at ?? ''}
        title=${row.requested_at ? formatLocalDateTime(row.requested_at) : ''}
        >${fact}</time
      >`;
    }
    const left = timeLeft(row.deadline);
    if (!left && row.evidence.source === 'agent' && row.evidence.failed) {
      // The queue is ordered by session activity, including successful calls.
      const failedAt = row.evidence.last_failed_at;
      if (
        typeof failedAt !== 'string' ||
        !Number.isFinite(Date.parse(failedAt))
      )
        return nothing;
      return html`<time
        datetime=${failedAt}
        title=${formatLocalDateTime(failedAt)}
        >${isOld(failedAt) ? 'last failed ' : ''}${formatRelativeTime(failedAt)}</time
      >`;
    }
    if (left) return html`<time datetime=${row.deadline ?? ''}>${left}</time>`;
    if (!row.requested_at) return nothing;
    return html`<time
      datetime=${row.requested_at}
      title=${formatLocalDateTime(row.requested_at)}
      >${formatRelativeTime(row.requested_at)}</time
    >`;
  }

  /** Remember the settled rows' heights at this width for the next visit. */
  private measure(): void {
    if (!this.loaded || this.failed || this.hidden || !this.total) return;
    const rows = [
      ...(this.shadowRoot?.querySelectorAll<HTMLElement>(
        '.rows > article[data-id]'
      ) ?? []),
    ];
    const w = Math.round(this.getBoundingClientRect().width);
    if (!rows.length || !w) return;
    saveSizes(this.cache, {
      w,
      rows: rows.map((a) => [
        a.className,
        // Tenths of a pixel: whole pixels would drift by the rounding.
        Math.round(a.getBoundingClientRect().height * 10) / 10,
      ]),
    });
  }

  /** The prior height of a placeholder row, when width and shape match. */
  private prior(shape: string, i: number): string | typeof nothing {
    const saved = this.fit ? this.sizes?.rows[i] : undefined;
    return saved?.[0] === shape
      ? `box-sizing:border-box;height:${saved[1]}px`
      : nothing;
  }

  protected willUpdate(): void {
    // The host's width does not depend on its rows: read it before paint.
    if (!this.loaded && this.sizes)
      this.fit =
        Math.round(this.getBoundingClientRect().width) === this.sizes.w;
    this.toggleAttribute(
      'data-estimating',
      !this.loaded && !this.failed && this.shapes === undefined
    );
    // Nothing waiting and nothing to say: leave no gap on Home.
    this.hidden =
      (!this.failed && !this.loaded && this.shapes?.length === 0) ||
      (this.loaded &&
        !this.failed &&
        (this.total === 0 || !this.rows.length) &&
        !this.partial);
  }

  render(): unknown {
    if (this.failed)
      return html`<p role="status">
        Could not refresh the Inbox.
        <button @click=${this.reload}>Retry</button>
      </p>`;
    if (!this.loaded)
      return html`<section class="reserved" aria-busy="true">
        <header>
          <span class="dot" aria-hidden="true"></span>
          <h2 data-skeleton-facts>Needs you</h2>
        </header>
        <div class="rows">
          ${
            // Before the count arrives, three compact rows: the smallest
            // shape three items take, so the count only adds to it.
            (this.shapes ?? UNKNOWN_SHAPES).map(
              (shape, i) =>
                html`<article
                  class=${shape}
                  style=${this.prior(shape, i)}
                  data-skeleton-row
                  aria-hidden="true"
                >
                  <span class="short"></span>
                  ${shape !== 'notice' ? html`<span class="line"></span>` : nothing}
                  ${shape === 'decision' || shape === 'ruled' || shape === 'discovery' ? html`<span class="line"></span>` : nothing}
                  ${shape === 'discovery' ? html`<span class="line wrap"></span>` : nothing}
                  <span class="act"></span>
                </article>`
            )
          }
        </div>
      </section>`;
    if (this.total === 0 || !this.rows.length)
      return this.partial
        ? html`<p>
            Some sources reached their limit.
            <a href="/console/inbox">Check Inbox</a>
          </p>`
        : nothing;
    return html`<section aria-labelledby="needs-you">
      <header>
        <span class="dot" aria-hidden="true"></span>
        <h2 id="needs-you">Needs you</h2>
        <span class="count"
          >${this.partial ? 'At least ' + this.total + ' waiting' : needsYouLabel(this.rows.length, this.total)}</span
        >
        <a href="/console/inbox">View all</a>
      </header>
      <div class="rows">
        ${repeat(
          this.rows,
          (row) => row.id,
          (row) => {
            const title = html`<p class="title" slot="title">
              <strong>${row.title}</strong>${this.when(row)}
            </p>`;
            return html`<article class=${this.shape(row)} data-id=${row.id}>
              ${
                // Agents and price gaps use the shared compact notice, so a
                // price gap can be fixed or dismissed for this person here.
                this.shape(row) === 'agent' || row.evidence.price_gap === true
                  ? html`<inbox-notice
                      compact
                      .row=${row}
                      .permissions=${currentConsoleSession()?.permissions}
                      >${title}</inbox-notice
                    >`
                  : html`${title}${this.body(row)}`
              }
            </article>`;
          }
        )}
      </div>
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-needs-you': InboxNeedsYou;
  }
}
