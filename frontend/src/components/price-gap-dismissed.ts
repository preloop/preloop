import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { isTokenRefresh } from '../api';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { hasPermission, type UserPermissions } from '../permissions';
import {
  listPriceGaps,
  PriceGapError,
  restorePriceGap,
  type PriceGap,
} from '../price-gap-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

/** Rows shown at once; more are revealed on request. */
const PAGE = 50;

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
  @state() private shown = PAGE;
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
      .alias {
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }
      [role='alert'],
      [role='status'] {
        margin: var(--sl-spacing-x-small) 0;
      }
    `,
  ];

  private get allowed(): boolean {
    return (
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_cost')
    );
  }

  private readonly onChanged = (): void => void this.load();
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
    this.busy = new Set();
    this.message = '';
    this.shown = PAGE;
  }

  /** Read this person's dismissed price notices. */
  async load(): Promise<void> {
    if (!this.allowed) {
      this.clear();
      return;
    }
    this.read?.abort();
    const controller = (this.read = new AbortController());
    const generation = ++this.generation;
    try {
      const items = await listPriceGaps({
        includeDismissed: true,
        signal: controller.signal,
      });
      if (controller.signal.aborted || generation !== this.generation) return;
      this.gaps = items.filter((gap) => gap.dismissed);
    } catch (error) {
      if (controller.signal.aborted || generation !== this.generation) return;
      // Access gone: show nothing rather than a list the person may not see.
      if (error instanceof PriceGapError && error.status === 403)
        this.gaps = [];
    }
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
    if (outcome === 'restored') {
      this.gaps = this.gaps.filter((g) => g.id !== gap.id);
      this.message = `${gap.model_alias} shows in your Inbox again.`;
      window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
      return;
    }
    this.message =
      outcome === 'refused'
        ? 'Could not restore this notice. It stays dismissed for you.'
        : 'It is not known whether this notice was restored. Checking again.';
    // Re-read so the list shows what the server holds now.
    if (outcome === 'unknown') void this.load();
  }

  render(): unknown {
    if (!this.allowed || (!this.gaps.length && !this.message)) return nothing;
    const visible = this.gaps.slice(0, this.shown);
    const rest = this.gaps.length - visible.length;
    return html`<details>
      <summary>
        Dismissed for you (${this.gaps.length.toLocaleString()})
      </summary>
      <p>
        Unpriced models you dismissed. Others still see them, and a new unpriced
        request or a change shows them again.
      </p>
      ${
        this.message
          ? html`<p role="status" aria-live="polite">${this.message}</p>`
          : nothing
      }
      <ul>
        ${visible.map(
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
      </ul>
      ${
        rest > 0
          ? html`<sl-button size="small" @click=${() => (this.shown += PAGE)}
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
