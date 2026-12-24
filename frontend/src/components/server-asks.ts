import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  ownServerRequests,
  SERVER_REQUESTS_CHANGED,
  withdrawServerRequest,
  type ServerRequest,
} from '../utils/server-requests';

/** An answer stays on the page this long; the Inbox keeps it after that. */
const DAY_MS = 86_400_000;
const SHOWN_MS = 14 * DAY_MS;
/** Home only brings news: a new answer, for a few days. */
const NEWS_MS = 3 * DAY_MS;

/** The servers this person asked for, each with its answer. */
@customElement('server-asks')
export class ServerAsks extends LitElement {
  /** Only the fresh answers, for Home. */
  @property({ type: Boolean }) news = false;
  @state() private rows: ServerRequest[] = [];
  @state() private busy = '';
  @state() private message = '';
  private lifetime = new AbortController();

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      section {
        margin: var(--sl-spacing-medium) 0;
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      ul {
        margin: 0;
        padding: 0;
        list-style: none;
      }
      li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
        overflow-wrap: anywhere;
      }
      li span {
        flex: 1 1 14rem;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      a {
        color: var(--console-link-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.lifetime = new AbortController();
    window.addEventListener(SERVER_REQUESTS_CHANGED, this.load);
    void this.load();
  }

  disconnectedCallback(): void {
    this.lifetime.abort();
    window.removeEventListener(SERVER_REQUESTS_CHANGED, this.load);
    super.disconnectedCallback();
  }

  private load = async (): Promise<void> => {
    const { signal } = this.lifetime;
    try {
      const rows = await ownServerRequests(signal);
      if (signal.aborted) return;
      const since = Date.now() - (this.news ? NEWS_MS : SHOWN_MS);
      this.rows = rows.filter(
        (row) =>
          (row.state === 'pending' && !this.news) ||
          (!['pending', 'withdrawn'].includes(row.state) &&
            !(Date.parse(utc(row.updated_at)) < since))
      );
    } catch {
      // An older server has no requests. The page works without this list.
    }
  };

  private async withdraw(row: ServerRequest): Promise<void> {
    if (this.busy) return;
    this.busy = row.id;
    this.message = '';
    try {
      await withdrawServerRequest(row.id);
      this.message = `You no longer ask for ${row.name}.`;
    } catch (error) {
      this.message = (error as Error).message;
    }
    this.busy = '';
    await this.load();
  }

  private answer(row: ServerRequest): unknown {
    if (row.state === 'connected')
      return html`<span>Connected. You can use it now.</span>
        ${row.server_id ? html`<a href=${`/console/tools?server=${encodeURIComponent(row.server_id)}`}>Open ${row.name}</a>` : nothing}`;
    if (row.state === 'declined')
      return html`<span>An admin declined: ${row.decision_reason}</span>`;
    return html`<span>Waiting for an admin.</span>
      <sl-button
        size="small"
        ?loading=${this.busy === row.id}
        aria-label=${`Withdraw the request for ${row.name}`}
        @click=${() => this.withdraw(row)}
        >Withdraw</sl-button
      >`;
  }

  render(): unknown {
    return html`${
        this.rows.length
          ? html`<section aria-label="Servers you asked for">
              <h2>Servers you asked for</h2>
              <ul>
                ${this.rows.map(
                  (row) =>
                    html`<li data-request=${row.id} data-state=${row.state}>
                      <strong>${row.name}</strong> ${this.answer(row)}
                    </li>`
                )}
              </ul>
            </section>`
          : nothing
      }
      <div role="status">${this.message}</div>`;
  }
}

/** The API sends UTC, with or without the offset. */
function utc(value: string): string {
  return /(Z|[+-]\d\d:?\d\d)$/.test(value) ? value : `${value}Z`;
}

declare global {
  interface HTMLElementTagNameMap {
    'server-asks': ServerAsks;
  }
}
