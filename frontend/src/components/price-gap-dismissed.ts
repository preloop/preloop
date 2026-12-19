import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isTokenRefresh } from '../api';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { hasPermission, type UserPermissions } from '../permissions';
import {
  PRICE_GAP_PAGE,
  PriceGapError,
  readPriceGaps,
  restorePriceGap,
  type PriceGap,
} from '../price-gap-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

/** Rows read and shown at once; more are read from the server on request. */
const PAGE = PRICE_GAP_PAGE;

/**
 * Inbox "Dismissed for you": the unpriced-model notices this person hid for
 * themselves, each with Restore. Separate from the account-wide Dismissed
 * list, which needs agent management and hides a row for everyone: this one
 * needs only spend access and touches nobody else's Inbox. It never decides
 * anything; Restore only shows the notice to this person again.
 */
@customElement('price-gap-dismissed')
export class PriceGapDismissed extends LitElement {
  /** The person's permissions; `undefined` while unknown. */
  @property({ attribute: false }) permissions: UserPermissions | undefined =
    undefined;

  @state() private gaps: PriceGap[] = [];
  /** The person's total from its own count read; null until known. */
  @state() private total: number | null = null;
  @state() private open = false;
  /** Rows are being read: the first page or the next one. */
  @state() private loading = false;
  @state() private failed = false;
  @state() private busy = new Set<string>();
  @state() private message = '';

  private read?: AbortController;
  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      details {
        margin-top: var(--sl-spacing-large);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      ul {
        padding: 0;
        margin: var(--sl-spacing-x-small) 0 0;
      }
      li {
        list-style: none;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .skeleton {
        width: 60%;
      }
      .alias {
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }
      [role='alert'],
      [role='status'] {
        margin: var(--sl-spacing-x-small) 0;
        overflow-wrap: anywhere;
      }
    `,
  ];

  private get allowed(): boolean {
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_cost')
    );
  }

  /** Set while this list announces its own Restore. */
  private announcing = false;
  private readonly onChanged = (): void => {
    // Its own Restore already removed the row: keep the place in the list.
    if (!this.announcing) void this.load();
  };
  private readonly onAuth = (event: Event): void => {
    // Another person or account: nothing of the last one stays on screen.
    if (isTokenRefresh(event)) return;
    this.clear();
    void this.load();
  };

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(INBOX_CHANGED_EVENT, this.onChanged);
    window.addEventListener('auth-change', this.onAuth);
  }

  disconnectedCallback(): void {
    window.removeEventListener(INBOX_CHANGED_EVENT, this.onChanged);
    window.removeEventListener('auth-change', this.onAuth);
    this.read?.abort();
    this.generation++;
    super.disconnectedCallback();
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('permissions')) void this.load();
  }

  private clear(): void {
    this.generation++;
    this.read?.abort();
    this.gaps = [];
    this.total = null;
    this.loading = false;
    this.failed = false;
    this.busy = new Set();
    this.message = '';
  }

  /** Losing spend access also removes any alias in the restore receipt. */
  private readFailed(error: unknown): void {
    if (error instanceof PriceGapError && error.status === 403) this.clear();
    else this.failed = true;
  }

  /**
   * Read this person's count of dismissed price notices, and the rows only
   * while the list is open. Rows come from the server 50 at a time, so an
   * account with more gaps than one reply holds still lists every one.
   */
  async load(): Promise<void> {
    if (!this.allowed) {
      this.clear();
      return;
    }
    this.read?.abort();
    const controller = (this.read = new AbortController());
    const generation = ++this.generation;
    const rows = this.open;
    this.loading = rows;
    this.failed = false;
    try {
      const page = await readPriceGaps({
        dismissedOnly: true,
        limit: rows ? PAGE : 0,
        signal: controller.signal,
      });
      if (controller.signal.aborted || generation !== this.generation) return;
      this.total = page.total;
      if (rows) this.gaps = page.items.filter((gap) => gap.dismissed);
    } catch (error) {
      if (controller.signal.aborted || generation !== this.generation) return;
      this.readFailed(error);
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  /** The next 50 rows, from the server. */
  private async more(): Promise<void> {
    if (this.loading || !this.allowed) return;
    const controller = (this.read = new AbortController());
    const generation = this.generation;
    this.loading = true;
    this.failed = false;
    try {
      const page = await readPriceGaps({
        dismissedOnly: true,
        offset: this.gaps.length,
        limit: PAGE,
        signal: controller.signal,
      });
      if (controller.signal.aborted || generation !== this.generation) return;
      const seen = new Set(this.gaps.map((gap) => gap.id));
      this.gaps = [
        ...this.gaps,
        ...page.items.filter((gap) => gap.dismissed && !seen.has(gap.id)),
      ];
      this.total = page.total;
    } catch (error) {
      if (controller.signal.aborted || generation !== this.generation) return;
      this.readFailed(error);
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private toggle(event: Event): void {
    const open = (event.currentTarget as HTMLDetailsElement).open;
    if (open === this.open) return;
    this.open = open;
    if (open && !this.gaps.length) void this.load();
  }

  private async restore(gap: PriceGap): Promise<void> {
    if (this.busy.has(gap.id) || !this.allowed) return;
    const generation = this.generation;
    this.busy = new Set(this.busy).add(gap.id);
    this.message = '';
    let outcome: 'restored' | 'refused' | 'unknown';
    try {
      await restorePriceGap(gap.id);
      outcome = 'restored';
    } catch (error) {
      outcome =
        error instanceof PriceGapError && error.status < 500
          ? 'refused'
          : 'unknown';
    }
    if (generation !== this.generation || !this.isConnected) return;
    const busy = new Set(this.busy);
    busy.delete(gap.id);
    this.busy = busy;
    // Check focus at reply time. The person may have moved to another row.
    const focused =
      this.shadowRoot?.activeElement?.closest('li')?.dataset.id === gap.id;
    if (outcome === 'restored') {
      this.gaps = this.gaps.filter((g) => g.id !== gap.id);
      if (this.total !== null) this.total = Math.max(0, this.total - 1);
      this.message = `${gap.model_alias} shows in your Inbox again.`;
      this.announcing = true;
      try {
        window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
      } finally {
        this.announcing = false;
      }
    } else {
      this.message =
        outcome === 'refused'
          ? 'Could not restore this notice. It stays dismissed for you.'
          : 'It is not known whether this notice was restored. Checking again.';
      // Re-read so the list shows what the server holds now.
      if (outcome === 'unknown') void this.load();
    }
    // A removed row must never leave Enter aimed at another Restore button.
    if (focused && outcome !== 'refused') {
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('[role="status"]')?.focus();
    }
  }

  render(): unknown {
    if (!this.allowed || (!this.total && !this.gaps.length && !this.message))
      return nothing;
    const total = Math.max(this.total ?? 0, this.gaps.length);
    const rest = total - this.gaps.length;
    return html`<details ?open=${this.open} @toggle=${this.toggle}>
      <summary>Dismissed for you (${total.toLocaleString()})</summary>
      <p>
        Unpriced models you dismissed. Others still see them, and a new unpriced
        request or a change shows them again.
      </p>
      <p role="status" aria-live="polite" tabindex="-1">${this.message}</p>
      ${
        this.open && this.loading && !this.gaps.length
          ? html`<ul aria-busy="true" aria-label="Loading dismissed notices">
              ${[0, 1, 2].map(
                () =>
                  html`<li><sl-skeleton class="skeleton"></sl-skeleton></li>`
              )}
            </ul>`
          : html`<ul>
              ${repeat(
                this.gaps,
                (gap) => gap.id,
                (gap) =>
                  html`<li data-id=${gap.id}>
                    <span class="alias">${gap.model_alias}</span>
                    · ${gap.requests.toLocaleString()} unpriced
                    ${gap.requests === 1 ? 'request' : 'requests'} · latest
                    <time
                      datetime=${gap.last_at}
                      title=${formatLocalDateTime(gap.last_at)}
                      >${formatLocalDateTime(gap.last_at)}
                      (${formatRelativeTime(gap.last_at)})</time
                    >
                    <sl-button
                      size="small"
                      variant="text"
                      ?loading=${this.busy.has(gap.id)}
                      aria-label=${`Restore ${gap.model_alias}`}
                      @click=${() => void this.restore(gap)}
                      ><sl-icon
                        slot="prefix"
                        name="arrow-counterclockwise"
                        aria-hidden="true"
                      ></sl-icon
                      >Restore</sl-button
                    >
                  </li>`
              )}
            </ul>`
      }
      ${
        this.failed
          ? html`<p role="alert">
              Could not load your dismissed notices.
              <sl-button
                size="small"
                variant="text"
                @click=${() =>
                  void (this.gaps.length ? this.more() : this.load())}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      ${
        this.open && rest > 0 && this.gaps.length && !this.failed
          ? html`<sl-button
              size="small"
              ?loading=${this.loading}
              @click=${() => void this.more()}
              >Show ${Math.min(rest, PAGE).toLocaleString()} more of
              ${rest.toLocaleString()}</sl-button
            >`
          : nothing
      }
    </details>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'price-gap-dismissed': PriceGapDismissed;
  }
}
