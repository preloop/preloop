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
  @state() private _arrived = false;

  private _pollTimer: ReturnType<typeof setTimeout> | null = null;
  private _pollStarted = 0;

  connectedCallback(): void {
    super.connectedCallback();
    void this._load().then(() => {
      if (this.checkoutStatus === 'processing' && this._state?.enabled) {
        this._pollStarted = Date.now();
        this._schedulePoll(this._state.balance_usd);
      }
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this._pollTimer) clearTimeout(this._pollTimer);
    this._pollTimer = null;
  }

  private async _fetchState(cursor?: string): Promise<CreditState | null> {
    const url = cursor
      ? `${CREDITS_URL}?cursor=${encodeURIComponent(cursor)}`
      : CREDITS_URL;
    try {
      const response = await fetchWithAuth(url);
      if (!response.ok) return null;
      return (await response.json()) as CreditState;
    } catch {
      return null;
    }
  }

  private async _load(): Promise<void> {
    const next = await this._fetchState();
    this._state = next;
    this._older = [];
    this._cursor = next?.next_cursor ?? null;
  }

  private _schedulePoll(startingBalance: string): void {
    if (Date.now() - this._pollStarted >= CREDIT_POLL_LIMIT_MS) return;
    this._pollTimer = setTimeout(async () => {
      this._pollTimer = null;
      await this._load();
      if (this._state && this._state.balance_usd !== startingBalance) {
        this._arrived = true;
        return;
      }
      if (this.isConnected) this._schedulePoll(startingBalance);
    }, CREDIT_POLL_INTERVAL_MS);
  }

  private async _showOlder(): Promise<void> {
    if (!this._cursor) return;
    const page = await this._fetchState(this._cursor);
    if (!page) {
      this._error = 'Could not load older credit history.';
      return;
    }
    this._older = [...this._older, ...page.history];
    this._cursor = page.next_cursor;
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
        this._error =
          typeof body?.detail === 'string'
            ? body.detail
            : 'Could not open checkout. Try again in a minute.';
        return;
      }
      if (body?.action === 'redirect' && typeof body.url === 'string') {
        this.navigate(body.url);
        return;
      }
      this._error =
        typeof body?.message === 'string'
          ? body.message
          : 'Could not open checkout. Try again in a minute.';
    } catch {
      this._error = 'Could not open checkout. Try again in a minute.';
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
              @click=${() => void this._showOlder()}
            >
              Show older
            </button>`
          : nothing
      }
    `;
  }

  render() {
    const state = this._state;
    if (!state?.enabled) return nothing;
    const held = Number(state.held_usd);
    return html`
      <section class="card" data-testid="prepaid-credit">
        <h2>Prepaid credit</h2>
        ${this._renderBanner()}
        <div class="balance" data-testid="credit-available">
          ${formatUsd(Number(state.available_usd))}
        </div>
        <p class="meta">
          Spent on built-in models after your monthly allowance.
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
                Low balance: hosted model calls stop when credit runs out.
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
        ${this._renderHistory([...state.history, ...this._older])}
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
