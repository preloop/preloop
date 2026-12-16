import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  INBOX_CHANGED_EVENT,
  INBOX_COUNT_EVENT,
  readInboxCounts,
  readInboxPage,
  type InboxRow,
} from '../console-inbox-item';
import consoleStyles from '../styles/console-styles.css?inline';
import './inbox-access';
import './inbox-decision';
import './inbox-discovery';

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
  @state() private loaded = false;
  private abort?: AbortController;
  private readonly reload = () => void this.load();
  private readonly onCount = (event: Event) => {
    const count = (event as CustomEvent<number>).detail;
    if (typeof count === 'number' && this.loaded) this.total = count;
  };

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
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
        font-size: var(--console-text-body);
        margin: 0 0 var(--sl-spacing-x-small);
      }
      .reserved {
        min-height: 0;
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
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener(INBOX_COUNT_EVENT, this.onCount);
    void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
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
      const [page, counts] = await Promise.all([
        readInboxPage({ state: 'waiting' }, null, 10, controller.signal),
        readInboxCounts({}, controller.signal),
      ]);
      this.rows = page.items
        .filter((row) => row.eligible)
        .slice(0, NEEDS_YOU_LIMIT);
      this.total = counts.waiting;
      this.loaded = true;
    } catch {
      // Never infer an empty queue from a failed read: keep what was shown.
    }
  }

  private body(row: InboxRow): unknown {
    switch (row.kind) {
      case 'approvals':
      case 'questions':
        return html`<inbox-decision compact .row=${row}></inbox-decision>`;
      case 'access':
        return html`<inbox-access .row=${row}></inbox-access>`;
      case 'discoveries':
        return html`<inbox-discovery .row=${row}></inbox-discovery>`;
      default:
        return html`<a
          href=${`/console/inbox?item=${encodeURIComponent(row.id)}`}
          >${row.detail || 'Open in Inbox'}</a
        >`;
    }
  }

  render(): unknown {
    if (!this.loaded || this.total === 0 || !this.rows.length) return nothing;
    return html`<section aria-labelledby="needs-you">
      <header>
        <h2 id="needs-you">Needs you</h2>
        <span>
          <span class="count"
            >${needsYouLabel(this.rows.length, this.total)}</span
          >
          · <a href="/console/inbox">View all</a>
        </span>
      </header>
      ${this.rows.map(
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
