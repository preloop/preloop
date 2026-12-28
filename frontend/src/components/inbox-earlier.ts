import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  dismissConsequence,
  dismissInboxItems,
  dismissSummary,
  inboxClosed,
} from '../console-inbox-dismiss';
import {
  INBOX_CHANGED_EVENT,
  readEarlier,
  type InboxRow,
} from '../console-inbox-item';
import type { UserPermissions } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { confirmDialog } from './confirm-dialog';
import './inbox-dismiss';
import { requestTitle, type InboxDecidedDetail } from './inbox-decision';
import './inbox-worker';

/** Pages one press may read. The server keeps 30 days of settled rows. */
const MAX_PAGES = 40;

/**
 * Earlier: worker questions and failures that need nobody any more.
 *
 * Folded, and in no count but its own. Each row says why it is here. Nothing
 * is read before the group is opened.
 */
@customElement('inbox-earlier')
export class InboxEarlier extends LitElement {
  /** The number from the count read. */
  @property({ type: Number }) count = 0;
  @property({ attribute: false }) permissions: UserPermissions = undefined;

  @state() private rows: InboxRow[] = [];
  @state() private cursor: string | null = null;
  @state() private ready = false;
  @state() private failed = false;
  @state() private busy = false;
  @state() private said = '';
  @state() private undo?: () => Promise<void>;
  private open = false;
  private read?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        margin-top: var(--sl-spacing-large);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      summary {
        cursor: pointer;
      }
      .intro,
      .said {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        margin: var(--sl-spacing-x-small) 0;
      }
      ul {
        margin: 0;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-large);
        list-style: none;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      li {
        display: flex;
        align-items: flex-start;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
      }
      li + li {
        border-top: 1px solid var(--console-hairline);
      }
      li details {
        flex: 1 1 auto;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      li inbox-worker {
        margin-top: var(--sl-spacing-small);
      }
      .title {
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
      }
      .why {
        display: block;
      }
      @media (max-width: 767px), (pointer: coarse) {
        summary {
          padding-block: 12px;
        }
        ul {
          padding-inline: var(--sl-spacing-medium);
        }
        sl-button {
          --sl-input-height-small: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(INBOX_CHANGED_EVENT, this.refresh);
  }

  disconnectedCallback(): void {
    window.removeEventListener(INBOX_CHANGED_EVENT, this.refresh);
    this.read?.abort();
    super.disconnectedCallback();
  }

  private readonly refresh = (): void => {
    if (this.open) void this.load();
  };

  private async load(more = false): Promise<void> {
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    this.failed = false;
    try {
      const page = await readEarlier(more ? this.cursor : null, signal);
      if (signal.aborted) return;
      this.rows = more ? [...this.rows, ...page.items] : page.items;
      this.cursor = page.next_cursor;
      this.ready = true;
    } catch {
      if (!signal.aborted) this.failed = true;
    }
  }

  private onDismissed(event: CustomEvent<InboxDecidedDetail>): void {
    event.stopPropagation();
    const { id, text, undo } = event.detail;
    this.rows = this.rows.filter((row) => row.id !== id);
    this.said = text;
    this.undo = undo;
  }

  private async takeBack(): Promise<void> {
    const { undo } = this;
    this.undo = undefined;
    try {
      await undo?.();
      this.said = '';
      inboxClosed();
    } catch {
      this.said = 'Could not undo this. Restore it under Dismissed.';
    }
  }

  /** Read what is left of the group, then close all of it after a confirm. */
  private async dismissAll(): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.said = '';
    this.undo = undefined;
    try {
      const rows = new Map(this.rows.map((row) => [row.id, row]));
      let { cursor } = this;
      for (let page = 0; cursor && page < MAX_PAGES; page++) {
        const next = await readEarlier(cursor);
        for (const row of next.items) rows.set(row.id, row);
        cursor = next.next_cursor;
      }
      const all = [...rows.values()].filter((row) => row.can_dismiss);
      if (
        !all.length ||
        !(await confirmDialog({
          title: `Dismiss ${all.length.toLocaleString()} earlier ${all.length === 1 ? 'item' : 'items'}?`,
          message: dismissConsequence(all),
          confirmLabel: 'Dismiss all',
          variant: 'primary',
        }))
      )
        return;
      this.said = dismissSummary(await dismissInboxItems(all));
      inboxClosed();
    } catch {
      this.said = 'Could not dismiss all of them. The list is read again.';
      inboxClosed();
    } finally {
      this.busy = false;
    }
  }

  private renderRow(row: InboxRow): unknown {
    const at = row.latest_at ?? row.requested_at;
    return html`<li data-id=${row.id}>
      <details>
        <summary>
          <span class="title">${requestTitle(row)}</span>
          <span class="why"
            >${row.settled?.text}${row.detail ? ` · ${row.detail}` : ''}${
              at
                ? html` ·
                    <time datetime=${at} title=${formatLocalDateTime(at)}
                      >${formatRelativeTime(at)}</time
                    >`
                : nothing
            }</span
          >
        </summary>
        <inbox-worker
          .row=${row}
          .permissions=${this.permissions}
        ></inbox-worker>
      </details>
      <inbox-dismiss .row=${row}></inbox-dismiss>
    </li>`;
  }

  render(): unknown {
    if (!this.count && !this.said) return nothing;
    const { rows } = this;
    return html`<details
      @toggle=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        this.open = (event.currentTarget as HTMLDetailsElement).open;
        if (this.open && !this.ready) void this.load();
      }}
    >
      <summary>Earlier (${this.count.toLocaleString()})</summary>
      <div class="intro">
        <span>These need nobody any more. Each one says why.</span>
        ${
          rows.some((row) => row.can_dismiss)
            ? html`<sl-button
                size="small"
                data-dismiss-all
                ?loading=${this.busy}
                ?disabled=${this.busy}
                @click=${() => void this.dismissAll()}
                >Dismiss all</sl-button
              >`
            : nothing
        }
      </div>
      ${
        this.said
          ? html`<p class="said">
              <span role="status">${this.said}</span>
              ${this.undo ? html`<sl-button size="small" @click=${() => void this.takeBack()}>Undo</sl-button>` : nothing}
            </p>`
          : nothing
      }
      ${
        this.failed
          ? html`<p role="alert">
              Could not load the earlier items.
              <sl-button size="small" @click=${() => void this.load()}
                >Retry</sl-button
              >
            </p>`
          : !this.ready
            ? html`<p role="status">Loading earlier items.</p>`
            : rows.length
              ? html`<ul @inbox-decided=${this.onDismissed}>
                  ${repeat(
                    rows,
                    (row) => row.id,
                    (row) => this.renderRow(row)
                  )}
                </ul>`
              : nothing
      }
      ${
        this.cursor
          ? html`<sl-button size="small" @click=${() => void this.load(true)}
              >Show more</sl-button
            >`
          : nothing
      }
    </details>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-earlier': InboxEarlier;
  }
}
