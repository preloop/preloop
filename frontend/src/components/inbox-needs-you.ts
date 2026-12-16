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
} from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { Router } from '../router';
import './inbox-access';
import './inbox-decision';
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
      section {
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          var(--console-surface)
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .count {
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      a {
        color: var(--console-link-color);
      }
      article {
        padding: var(--sl-spacing-small) 0;
      }
      article + article {
        border-top: 1px solid var(--console-hairline);
      }
      .title {
        overflow-wrap: anywhere;
        font-weight: 600;
        font-size: var(--console-text-body);
        margin: 0 0 var(--sl-spacing-x-small);
      }
      .reserved article {
        display: grid;
        gap: var(--sl-spacing-small);
        align-items: center;
      }
      /* Reserve the same space for the title, facts and controls on both
         sides of the read. Longer evidence can still expand the row. */
      @media (min-width: 768px) {
        .reserved article,
        article:has(inbox-decision) {
          box-sizing: border-box;
          min-height: 10rem;
        }
        @container (max-width:60rem) {
          .reserved article,
          article:has(inbox-decision) {
            min-height: 11rem;
          }
        }
        .reserved article span {
          height: var(--sl-spacing-small);
        }
      }
      @media (max-width: 767px) {
        .reserved article {
          gap: var(--sl-spacing-medium);
        }
      }
      .reserved span {
        background: var(--sl-color-neutral-100);
        border-radius: var(--sl-border-radius-medium);
        height: 1em;
      }
      .reserved span:nth-child(even) {
        width: 75%;
      }
      @media (max-width: 767px) {
        section {
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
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
    void this.load();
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
          readInboxPage({ state: 'waiting' }, null, 10, signal),
          readInboxCounts({}, signal, cache),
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
      (changed.has('loaded') || changed.has('failed')) &&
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
        return html`<inbox-discovery .row=${row}></inbox-discovery>`;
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

  render(): unknown {
    if (this.failed)
      return html`<p role="status">
        Could not refresh the Inbox.
        <button @click=${this.reload}>Retry</button>
      </p>`;
    if (!this.loaded)
      return html`<section class="reserved" aria-busy="true">
        <header><h2 data-skeleton-facts>Needs you</h2></header>
        ${Array.from(
          { length: NEEDS_YOU_LIMIT },
          () =>
            html`<article data-skeleton-row>
              ${Array.from({ length: 6 }, () => html`<span aria-hidden="true"></span>`)}
            </article>`
        )}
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
        <h2 id="needs-you">Needs you</h2>
        <span>
          <span class="count"
            >${this.partial ? 'At least ' + this.total + ' waiting' : needsYouLabel(this.rows.length, this.total)}</span
          >
          · <a href="/console/inbox">View all</a>
        </span>
      </header>
      ${repeat(
        this.rows,
        (row) => row.id,
        (row) =>
          html`<article data-id=${row.id}>
            <p class="title">${row.title}</p>
            ${this.body(row)}
          </article>`
      )}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-needs-you': InboxNeedsYou;
  }
}
