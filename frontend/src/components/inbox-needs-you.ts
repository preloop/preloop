import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  INBOX_CHANGED_EVENT,
  INBOX_COUNT_EVENT,
  publishInboxCount,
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
import './inbox-notice';

/** Home shows this many items open; above it, the first ones and the total. */
export const NEEDS_YOU_LIMIT = 3;

/** "3 waiting" or "3 of 7 waiting", as the strip heads its items. */
export function needsYouLabel(shown: number, total: number): string {
  return shown < total ? `${shown} of ${total} waiting` : `${total} waiting`;
}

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
  private abort?: AbortController;
  private cache?: ConsoleReadCache;
  private unbind?: () => void;
  private clear = (): void => {
    this.abort?.abort();
    this.rows = [];
    this.shapes = undefined;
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
      @media (max-width: 767px) {
        .reserved article.discovery {
          min-height: 12.25rem;
          box-sizing: border-box;
          align-content: center;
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
    const counts = this.cache?.peek<InboxCounts>({
      resource: 'console.inbox.count',
      filters: { q: '' },
      range: '30d',
    })?.value;
    if (counts) this.reserve(counts);
    void this.load();
  }

  // A count can establish a uniform queue. For a mixed queue only the
  // ordered page establishes which shapes to reserve above the fold.
  private reserve(counts: InboxCounts): void {
    if (this.loaded || this.shapes || counts.partial) return;
    const kind = Object.entries(counts.by_kind ?? {}).find(
      ([, n]) => n === counts.waiting
    )?.[0];
    const shape =
      kind === 'limits'
        ? 'notice'
        : kind === 'discoveries'
          ? 'discovery'
          : 'decision';
    this.shapes = Array(
      Math.min(NEEDS_YOU_LIMIT, Math.max(0, counts.waiting))
    ).fill(shape);
  }

  private shape(row: InboxRow): string {
    if (row.kind === 'discoveries') return 'discovery';
    return ['approvals', 'questions', 'access'].includes(row.kind) ||
      ['agent', 'mcp'].includes(String(row.evidence.source))
      ? 'decision'
      : 'notice';
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbind?.();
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
        const [page, counts] = await Promise.all([
          readInboxPage({ state: 'waiting' }, null, 10, signal).then((page) => {
            if (!controller.signal.aborted && !this.loaded)
              this.shapes = page.items
                .filter((row) => row.eligible)
                .slice(0, NEEDS_YOU_LIMIT)
                .map((row) => this.shape(row));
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
        this.rows = value.rows;
        this.total = value.waiting;
        this.partial = value.partial;
        this.failed = false;
        this.loaded = true;
      };
      const result = cache?.read(
        { resource: 'console.home.inbox' },
        read,
        controller.signal
      );
      if (result?.hit) show(result.hit.value);
      const fresh = await (result?.refresh ?? read(controller.signal));
      show(fresh);
      // The badge follows the fresh read, pending decisions included.
      if (!controller.signal.aborted && !cache?.disposed)
        publishInboxCount(fresh.waiting);
    } catch (error) {
      if (controller.signal.aborted) return;
      this.failed = true;
      const status = (error as { status?: number }).status;
      if (!controller.signal.aborted && (status === 401 || status === 403))
        this.clear();
    }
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
        if (row.evidence.source === 'mcp' || row.evidence.source === 'agent')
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
    if (left) return html`<time datetime=${row.deadline ?? ''}>${left}</time>`;
    if (!row.requested_at) return nothing;
    return html`<time
      datetime=${row.requested_at}
      title=${formatLocalDateTime(row.requested_at)}
      >${formatRelativeTime(row.requested_at)}</time
    >`;
  }

  protected willUpdate(): void {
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
          ${Array.from(
            { length: this.shapes?.length ?? NEEDS_YOU_LIMIT },
            (_, i) =>
              html`<article
                class=${this.shapes?.[i] ?? 'decision'}
                data-skeleton-row
                aria-hidden="true"
              >
                <span class="short"></span
                >${this.shapes?.[i] === 'notice' ? nothing : html`<span class="line"></span><span class="line"></span>`}<span
                  class="act"
                ></span>
              </article>`
          )}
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
          (row) =>
            html`<article class=${this.shape(row)} data-id=${row.id}>
              <p class="title">
                <strong>${row.title}</strong>${this.when(row)}
              </p>
              ${this.body(row)}
            </article>`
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
