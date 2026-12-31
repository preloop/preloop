import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { REST_API_PREFIX } from '../api-path';
import { fetchWithAuth } from '../api';
import { formatUsd } from '../utils/money';
import { parseUTCDate } from '../utils/date';

/** One purchasable credit pack, from the server catalog. */
export interface CreditPack {
  id: string;
  amount_usd: number;
}

/** One credit movement in the account history. */
export interface CreditHistoryEntry {
  id: string;
  created_at: string;
  type: string;
  /** Signed decimal string: positive adds credit, negative spends it. */
  amount_usd: string;
  balance_after_usd: string;
}

/** `GET /billing/credits`, served by the billing plugin. */
export interface CreditState {
  enabled: boolean;
  available_usd: string;
  balance_usd: string;
  held_usd: string;
  low_balance: boolean;
  next_expiry: { amount_usd: string; expires_at: string } | null;
  packs: CreditPack[];
  can_buy: boolean;
  buy_blocked_reason: string | null;
  history: CreditHistoryEntry[];
  next_cursor: string | null;
}

const TYPE_LABELS: Record<string, string> = {
  purchase: 'Purchase',
  usage: 'Usage',
  refund: 'Refund',
  dispute: 'Dispute',
  expired: 'Expired',
  adjustment: 'Adjustment',
  promotional_grant: 'Promotional grant',
};

/** How long, and how often, to wait for a paid checkout to show up. */
export const CREDIT_POLL_INTERVAL_MS = 3000;
export const CREDIT_POLL_LIMIT_MS = 60000;

const CREDITS_URL = `${REST_API_PREFIX}/billing/credits`;

/** Session key holding when the reader left for checkout, in ms. */
export const CHECKOUT_STARTED_KEY = 'preloop:credit-checkout-started';
/** A checkout session stays open about this long. */
const CHECKOUT_LIFETIME_MS = 35 * 60 * 1000;
const CHECKOUT_FAILED = 'Could not open checkout. Try again in a minute.';

type FetchResult =
  { kind: 'ok'; state: CreditState } | { kind: 'absent' } | { kind: 'error' };

function signedUsd(value: string): string {
  const amount = Number(value);
  const sign = amount > 0 ? '+' : amount < 0 ? '−' : '';
  return `${sign}${formatUsd(Math.abs(amount))}`;
}

function shortDate(value: string): string {
  return parseUTCDate(value).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

/**
 * The prepaid credit card on the plan page.
 *
 * Renders nothing unless the billing plugin answers that prepaid credit is
 * enabled, so an installation without it (or with the flag off) looks
 * exactly as before. The browser coming back from checkout never grants
 * credit: the card only says the payment is processing and re-reads the
 * balance until the server has recorded it.
 */
@customElement('billing-prepaid-credit')
export class BillingPrepaidCredit extends LitElement {
  /** Where checkout sends the browser back to. */
  @property({ attribute: 'return-to' }) returnTo = '/console/settings/plan';
  /** `processing` or `cancelled`, from the `?credits=` the checkout returned. */
  @property({ attribute: 'checkout-status' }) checkoutStatus = '';

  /** Sends the browser to checkout; replaced in tests. */
  navigate: (url: string) => void = (url) => window.location.assign(url);

  @state() private _state: CreditState | null = null;
  @state() private _older: CreditHistoryEntry[] = [];
  @state() private _cursor: string | null = null;
  @state() private _buying = '';
  @state() private _error = '';
  /** The first read failed for a reason other than "not offered here". */
  @state() private _loadFailed = false;
  @state() private _loadingOlder = false;
  @state() private _arrived = false;
  @state() private _pollExpired = false;

  private _pollTimer: ReturnType<typeof setTimeout> | null = null;
  private _pollStarted = 0;
  /** Purchases recorded at or after this instant belong to this checkout. */
  private _checkoutStartedAt = 0;

  connectedCallback(): void {
    super.connectedCallback();
    if (this.checkoutStatus === 'processing') {
      this._checkoutStartedAt = this._takeCheckoutStart();
    }
    window.addEventListener('hashchange', this._goToAnchor);
    void this._load().then(() => {
      void this.updateComplete.then(() => this._goToAnchor());
      if (this.checkoutStatus !== 'processing') return;
      if (this._purchaseArrived()) {
        this._arrived = true;
        return;
      }
      // Poll even when the first read failed: a blip right after paying
      // must not leave the reader without their balance.
      if (this._state?.enabled || this._loadFailed) {
        this._pollStarted = Date.now();
        this._schedulePoll();
      }
    });
  }

  /** Messages link to `#credit`; the browser cannot find it in here. */
  private _goToAnchor = (): void => {
    if (location.hash !== '#credit' && !this.checkoutStatus) return;
    const title = this.renderRoot.querySelector<HTMLElement>('#credit h2');
    title?.scrollIntoView({ block: 'start' });
    title?.focus({ preventScroll: true });
  };

  disconnectedCallback(): void {
    window.removeEventListener('hashchange', this._goToAnchor);
    super.disconnectedCallback();
    if (this._pollTimer) clearTimeout(this._pollTimer);
    this._pollTimer = null;
  }

  /**
   * When the checkout this return belongs to was opened.
   *
   * Stored just before leaving for checkout. Without it (another tab, or a
   * bookmarked return link) any purchase from the last checkout lifetime
   * counts, which is how long a checkout session stays open.
   */
  private _takeCheckoutStart(): number {
    const fallback = Date.now() - CHECKOUT_LIFETIME_MS;
    try {
      const stored = Number(sessionStorage.getItem(CHECKOUT_STARTED_KEY));
      sessionStorage.removeItem(CHECKOUT_STARTED_KEY);
      return Number.isFinite(stored) && stored > 0 ? stored : fallback;
    } catch {
      return fallback;
    }
  }

  /** A server-recorded purchase newer than this checkout, not a balance delta. */
  private _purchaseArrived(): boolean {
    return (this._state?.history ?? []).some(
      (entry) =>
        entry.type === 'purchase' &&
        parseUTCDate(entry.created_at).getTime() >= this._checkoutStartedAt
    );
  }

  private async _fetchState(cursor?: string): Promise<FetchResult> {
    const url = cursor
      ? `${CREDITS_URL}?cursor=${encodeURIComponent(cursor)}`
      : CREDITS_URL;
    try {
      const response = await fetchWithAuth(url);
      // 404: this installation does not offer prepaid credit at all.
      if (response.status === 404) return { kind: 'absent' };
      if (!response.ok) return { kind: 'error' };
      return { kind: 'ok', state: (await response.json()) as CreditState };
    } catch {
      return { kind: 'error' };
    }
  }

  /**
   * Read the newest page. A failure keeps the last known state, and a
   * refresh keeps older pages the reader already opened.
   */
  private async _load(): Promise<void> {
    const result = await this._fetchState();
    if (result.kind === 'error') {
      if (!this._state) this._loadFailed = true;
      return;
    }
    this._loadFailed = false;
    const previous = this._state;
    this._state = result.kind === 'ok' ? result.state : null;
    if (previous === null) {
      this._cursor = this._state?.next_cursor ?? null;
      return;
    }
    // The cursor still points past the page read before. Keep that page's
    // entries below the new one, so an entry newer movements pushed off the
    // first page is neither lost nor skipped; rendering drops duplicates.
    this._older = [...previous.history, ...this._older];
  }

  private _schedulePoll(): void {
    if (Date.now() - this._pollStarted >= CREDIT_POLL_LIMIT_MS) {
      this._pollExpired = true;
      return;
    }
    this._pollTimer = setTimeout(async () => {
      this._pollTimer = null;
      await this._load();
      if (this._purchaseArrived()) {
        this._arrived = true;
        return;
      }
      if (this.isConnected) this._schedulePoll();
    }, CREDIT_POLL_INTERVAL_MS);
  }

  private async _showOlder(): Promise<void> {
    if (!this._cursor || this._loadingOlder) return;
    this._loadingOlder = true;
    try {
      const page = await this._fetchState(this._cursor);
      if (page.kind !== 'ok') {
        this._error = 'Could not load older credit history.';
        return;
      }
      this._older = [...this._older, ...page.state.history];
      this._cursor = page.state.next_cursor;
    } finally {
      this._loadingOlder = false;
    }
  }

  private async _retry(): Promise<void> {
    await this._load();
  }

  private async _buy(pack: CreditPack): Promise<void> {
    this._buying = pack.id;
    this._error = '';
    try {
      const response = await fetchWithAuth(`${CREDITS_URL}/checkout`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pack_id: pack.id, return_to: this.returnTo }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = body?.detail;
        this._error =
          typeof detail === 'string'
            ? detail
            : typeof detail?.message === 'string'
              ? detail.message
              : CHECKOUT_FAILED;
        return;
      }
      if (body?.action === 'redirect' && typeof body.url === 'string') {
        try {
          sessionStorage.setItem(CHECKOUT_STARTED_KEY, String(Date.now()));
        } catch {
          // Without storage the return page falls back to a time window.
        }
        this.navigate(body.url);
        return;
      }
      this._error =
        typeof body?.message === 'string' ? body.message : CHECKOUT_FAILED;
    } catch {
      this._error = CHECKOUT_FAILED;
    } finally {
      this._buying = '';
    }
  }

  private _renderBanner() {
    if (this.checkoutStatus === 'cancelled') {
      return html`<p class="banner" role="status" data-testid="credit-banner">
        Checkout cancelled. Nothing was charged.
      </p>`;
    }
    if (this.checkoutStatus === 'processing') {
      return html`<p class="banner" role="status" data-testid="credit-banner">
        ${
          this._arrived
            ? 'Payment received. Your credit is ready to use.'
            : this._pollExpired
              ? 'Your payment is still being processed. Refresh this page in a few minutes to see your credit.'
              : 'Payment received. Your credit appears here within a few seconds.'
        }
      </p>`;
    }
    return nothing;
  }

  private _renderHistory(entries: CreditHistoryEntry[]) {
    if (!entries.length) {
      return html`<p class="meta" data-testid="credit-history-empty">
        No credit movements yet.
      </p>`;
    }
    return html`
      <table class="history" data-testid="credit-history">
        <thead>
          <tr>
            <th scope="col">Date</th>
            <th scope="col">Type</th>
            <th scope="col" class="num">Amount</th>
            <th scope="col" class="num">Balance after</th>
          </tr>
        </thead>
        <tbody>
          ${entries.map(
            (entry) =>
              html`<tr>
                <td>${shortDate(entry.created_at)}</td>
                <td>${TYPE_LABELS[entry.type] ?? entry.type}</td>
                <td class="num ${Number(entry.amount_usd) > 0 ? 'credit' : ''}">
                  ${signedUsd(entry.amount_usd)}
                </td>
                <td class="num">
                  ${formatUsd(Number(entry.balance_after_usd))}
                </td>
              </tr>`
          )}
        </tbody>
      </table>
      ${
        this._cursor
          ? html`<button
              class="link"
              data-testid="credit-older"
              ?disabled=${this._loadingOlder}
              @click=${() => void this._showOlder()}
            >
              Show older
            </button>`
          : nothing
      }
    `;
  }

  /** The newest page then older pages, each entry once. */
  private _entries(state: CreditState): CreditHistoryEntry[] {
    const seen = new Set<string>();
    return [...state.history, ...this._older].filter((entry) => {
      if (seen.has(entry.id)) return false;
      seen.add(entry.id);
      return true;
    });
  }

  render() {
    const state = this._state;
    if (!state && this._loadFailed) {
      return html`<section class="card" data-testid="prepaid-credit-error">
        <h2>Prepaid credit</h2>
        ${this._renderBanner()}
        <p class="error" role="alert">Could not load your prepaid credit.</p>
        <button
          class="link"
          data-testid="credit-retry"
          @click=${() => void this._retry()}
        >
          Try again
        </button>
      </section>`;
    }
    if (!state?.enabled) return nothing;
    const held = Number(state.held_usd);
    return html`
      <section class="card" id="credit" data-testid="prepaid-credit">
        <h2 tabindex="-1">Prepaid credit</h2>
        ${this._renderBanner()}
        <div class="balance" data-testid="credit-available">
          ${formatUsd(Number(state.available_usd))}
        </div>
        <p class="meta">
          Built-in models use included credit first. Each credit costs $1 and
          expires after 12 months.
        </p>
        ${
          held > 0
            ? html`<p class="meta" data-testid="credit-held">
                ${formatUsd(held)} held by calls in progress
              </p>`
            : nothing
        }
        ${
          state.next_expiry
            ? html`<p class="meta" data-testid="credit-expiry">
                ${formatUsd(Number(state.next_expiry.amount_usd))} expires on
                ${shortDate(state.next_expiry.expires_at)}
              </p>`
            : nothing
        }
        ${
          state.low_balance
            ? html`<p class="low" role="status" data-testid="credit-low">
                Low balance. Buy credit to keep using built-in models after
                included credit runs out.
              </p>`
            : nothing
        }
        <div class="packs">
          ${state.packs.map(
            (pack) =>
              html`<button
                class="buy"
                data-testid="credit-buy-${pack.id}"
                ?disabled=${!state.can_buy || this._buying !== ''}
                @click=${() => void this._buy(pack)}
              >
                Buy ${formatUsd(pack.amount_usd).replace(/\.00$/, '')}
              </button>`
          )}
        </div>
        ${
          !state.can_buy && state.buy_blocked_reason
            ? html`<p class="meta" data-testid="credit-blocked">
                ${state.buy_blocked_reason}
              </p>`
            : nothing
        }
        ${
          this._error
            ? html`<p class="error" role="alert" data-testid="credit-error">
                ${this._error}
              </p>`
            : nothing
        }
        <h3>History</h3>
        ${this._renderHistory(this._entries(state))}
      </section>
    `;
  }

  static styles = css`
    :host {
      display: block;
    }
    .card {
      background: var(--console-surface, transparent);
      border-radius: 12px;
      padding: 1.5rem;
      margin: 1rem 0 2rem;
    }
    h2 {
      font-size: 1.1rem;
      font-weight: 600;
      margin: 0 0 0.75rem;
    }
    h3 {
      font-size: 0.95rem;
      font-weight: 600;
      margin: 1.5rem 0 0.5rem;
    }
    .balance {
      font-size: 2rem;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }
    .meta {
      margin: 0.25rem 0;
      font-size: 0.8125rem;
      color: var(--sl-color-neutral-600);
    }
    .banner {
      margin: 0 0 0.75rem;
      padding: 0.5rem 0.75rem;
      border-radius: 4px;
      font-size: 0.875rem;
      background: color-mix(in srgb, #30c9e8 16%, transparent);
    }
    .low {
      margin: 0.5rem 0;
      padding: 0.5rem 0.75rem;
      border-radius: 4px;
      font-size: 0.875rem;
      background: color-mix(in srgb, #f2a93b 16%, transparent);
    }
    .error {
      color: #ff5d5d;
      font-size: 0.875rem;
    }
    .packs {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-top: 1rem;
    }
    .buy {
      min-height: 44px;
      padding: 0 1rem;
      border: 0;
      border-radius: 4px;
      background: #0284c7;
      color: #fff;
      font: inherit;
      font-weight: 500;
      cursor: pointer;
    }
    .buy[disabled] {
      opacity: 0.5;
      cursor: not-allowed;
    }
    .history {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.875rem;
    }
    .history th,
    .history td {
      padding: 0.4rem 0.5rem;
      text-align: left;
      border-bottom: 1px solid var(--console-hairline, transparent);
    }
    .history th {
      font-size: 0.8125rem;
      font-weight: 500;
      color: var(--sl-color-neutral-600);
    }
    .history .num {
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
    .history .credit {
      color: #26d962;
    }
    .link {
      margin-top: 0.5rem;
      min-height: 44px;
      background: none;
      border: 0;
      padding: 0;
      color: var(--sl-color-primary-600);
      font: inherit;
      cursor: pointer;
    }
  `;
}

declare global {
  interface HTMLElementTagNameMap {
    'billing-prepaid-credit': BillingPrepaidCredit;
  }
}
