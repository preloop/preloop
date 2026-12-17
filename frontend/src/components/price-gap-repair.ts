import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import { createModelPriceOverride, deleteModelPriceOverride } from '../api';
import { currentConsoleSession } from '../console-session';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import {
  listPriceGaps,
  type PriceGap,
  type PriceGapHistorical,
} from '../price-gap-api';
import {
  repricePastUsage,
  SpendReadError,
  type RepricePreview,
} from '../spend-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { repriceFacts, repriceStyles } from './reprice-usage';

type Step =
  | 'loading'
  | 'unavailable'
  | 'form'
  | 'reviewing'
  | 'review'
  | 'applying'
  | 'done'
  | 'failed';

/** Rates as typed: USD per 1M tokens, and USD per request. */
interface Draft {
  input: string;
  output: string;
  cached: string;
  request: string;
}

const EMPTY: Draft = { input: '', output: '', cached: '', request: '' };

/** Why the exact past period cannot be priced here, in one sentence. */
export function unavailableText(reason: PriceGapHistorical['reason']): string {
  switch (reason) {
    case 'no_model_record':
      return 'These requests have no model you can open, so past estimates cannot be recalculated for them here.';
    case 'ambiguous':
      return 'More than one provider or model answers to this alias, so no price is matched to these requests.';
    case 'provider_unknown':
      return 'These requests name no provider, so a price cannot be scoped to them.';
    case 'overrides_unavailable':
      return 'Custom model prices are not available on this account. An admin can set the price on Models.';
    case 'no_access':
      return 'An admin with model and budget access can price these requests.';
    case 'window_too_long':
      return 'These requests span more than 92 days. Apply prices in parts from Spend.';
    case 'use_editor':
      return 'Set the price on the model, then apply it to past usage.';
    default:
      return 'Pricing these requests is not available.';
  }
}

/** `2026-11-02 09:30:00`, from a UTC ISO time. */
function utcPlain(at: string): string {
  return at.replace('T', ' ').replace(/(\.\d+)?(\+00:00|Z)$/, '');
}

function utc(at: string): string {
  return utcPlain(at) + ' UTC';
}

/** A nonnegative number from a field, `null` when blank, NaN when invalid. */
function amount(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : NaN;
}

/**
 * Price the exact past period of one unpriced model when its model record
 * has no editor here (built-in, retired, turned off or renamed). Saves an
 * account price override for that provider, alias and UTC window only,
 * previews the account-wide recalculation, and applies it only after an
 * explicit confirmation. Cancelling or a failed review removes the
 * override again, so nothing changes without the person's confirmation.
 */
@customElement('price-gap-repair')
export class PriceGapRepair extends LitElement {
  /** The gap's Inbox item id, `price:<alias>`. */
  @property() gapId = '';

  @state() private step: Step = 'loading';
  @state() private gap: PriceGap | null = null;
  @state() private draft: Draft = { ...EMPTY };
  @state() private error = '';
  @state() private preview: RepricePreview | null = null;
  @state() private result: RepricePreview | null = null;
  @state() private isOpen = false;

  @query('sl-dialog') private dialog?: HTMLElement & { open: boolean };

  /** The override saved for the review, removed unless it is applied. */
  private overrideId: string | null = null;
  private returnFocus: HTMLElement | null = null;
  private epoch = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    repriceStyles,
    css`
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .fields {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-small);
        margin: var(--sl-spacing-small) 0;
      }
      /* The review facts, laid out as in Spend's Apply to past usage. */
      dl.facts {
        display: grid;
        grid-template-columns: max-content 1fr;
        margin: var(--sl-spacing-small) 0 0;
      }
      dl.facts dt,
      dl.facts dd {
        margin: 0;
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dl.facts dt {
        color: var(--console-meta-color);
        padding-right: var(--sl-spacing-large);
      }
      dl.scope {
        margin: 0 0 var(--sl-spacing-small);
      }
      dl.scope div {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dl.scope dt {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      dl.scope dd {
        margin: 2px 0 0;
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
    `,
  ];

  /** Open the dialog and read the gap's current offer from the server. */
  async show(): Promise<void> {
    const active = this.getRootNode() as Document | ShadowRoot;
    this.returnFocus = (active.activeElement as HTMLElement | null) ?? null;
    this.isOpen = true;
    this.reset();
    const epoch = ++this.epoch;
    this.step = 'loading';
    try {
      const gaps = await listPriceGaps({ includeDismissed: true });
      if (epoch !== this.epoch) return;
      this.gap = gaps.find((gap) => gap.id === this.gapId) ?? null;
      this.step = this.gap?.historical.available ? 'form' : 'unavailable';
    } catch {
      if (epoch !== this.epoch) return;
      this.error = 'Could not load this price gap. Retry.';
      this.step = 'failed';
    }
  }

  private reset(): void {
    this.draft = { ...EMPTY };
    this.error = '';
    this.preview = null;
    this.result = null;
  }

  private get offer(): PriceGapHistorical | null {
    return this.gap?.historical ?? null;
  }

  private rates():
    | {
        input_price_per_1k: number | null;
        output_price_per_1k: number | null;
        cache_read_input_price_per_1k: number | null;
        request_price: number | null;
      }
    | string {
    const input = amount(this.draft.input);
    const output = amount(this.draft.output);
    const cached = amount(this.draft.cached);
    const request = amount(this.draft.request);
    const values = [input, output, cached, request];
    if (values.some((v) => Number.isNaN(v)) || values.every((v) => v === null))
      return 'Enter a nonnegative input, output or request price.';
    const per1k = (value: number | null) =>
      value === null ? null : value / 1000;
    return {
      input_price_per_1k: per1k(input),
      output_price_per_1k: per1k(output),
      cache_read_input_price_per_1k: per1k(cached),
      request_price: request,
    };
  }

  private async removeOverride(): Promise<void> {
    const id = this.overrideId;
    this.overrideId = null;
    if (!id) return;
    try {
      await deleteModelPriceOverride(id);
    } catch {
      this.error =
        'The draft price could not be removed. Remove it under Spend > Prices.';
    }
  }

  /** Save the scoped draft price and read what the recalculation would do. */
  private async review(): Promise<void> {
    const offer = this.offer;
    const rates = this.rates();
    if (!offer || typeof rates === 'string') {
      this.error = typeof rates === 'string' ? rates : '';
      return;
    }
    const epoch = this.epoch;
    this.step = 'reviewing';
    this.error = '';
    try {
      await this.removeOverride();
      const saved = await createModelPriceOverride({
        ai_model_id: offer.ai_model_id,
        provider_name: offer.provider,
        model_alias: offer.model_alias,
        currency: 'USD',
        fx_rate_to_usd: null,
        ...rates,
        cache_creation_input_price_per_1k: null,
        price_per_1k: null,
        discount_percent: null,
        prepaid_token_balance: null,
        prepaid_credit_balance_usd: null,
        effective_from: offer.start,
        effective_until: offer.end,
        is_active: true,
        notes: 'Historical price for unpriced requests',
      });
      this.overrideId = saved.id;
      if (epoch !== this.epoch) return void this.removeOverride();
      const preview = await repricePastUsage({
        start_date: offer.start,
        end_date: offer.end,
        only_unpriced: true,
        dry_run: true,
      });
      if (epoch !== this.epoch) return void this.removeOverride();
      this.preview = preview;
      this.step = 'review';
    } catch (error) {
      await this.removeOverride();
      if (epoch !== this.epoch) return;
      this.error =
        error instanceof Error && error.message
          ? error.message
          : 'Could not review this price.';
      this.step = 'form';
    }
  }

  /** Apply the reviewed recalculation; only this keeps the draft price. */
  private async apply(): Promise<void> {
    const offer = this.offer;
    const token = this.preview?.preview_token;
    if (!offer || !token) return;
    const epoch = this.epoch;
    this.step = 'applying';
    this.error = '';
    try {
      const result = await repricePastUsage({
        start_date: offer.start,
        end_date: offer.end,
        only_unpriced: true,
        dry_run: false,
        preview_token: token,
      });
      if (epoch !== this.epoch) return;
      this.overrideId = null;
      this.result = result;
      this.step = 'done';
      currentConsoleSession()?.cache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    } catch (error) {
      if (epoch !== this.epoch) return;
      if (error instanceof SpendReadError && error.status === 409) {
        // The rates or dates moved: keep the draft and ask for a new review.
        this.preview = null;
        this.error = 'Review the change again.';
        this.step = 'form';
        return;
      }
      await this.removeOverride();
      this.preview = null;
      this.error =
        'Could not apply to past usage. Nothing changed. Check again.';
      this.step = 'form';
    }
  }

  /** Back to the rates: the reviewed draft is removed before a new review. */
  private async change(): Promise<void> {
    await this.removeOverride();
    this.preview = null;
    this.step = 'form';
  }

  private close(): void {
    if (this.dialog) this.dialog.open = false;
  }

  private async afterHide(event: Event): Promise<void> {
    if (event.target !== event.currentTarget) return;
    this.epoch++;
    this.isOpen = false;
    // Cancel discards the draft: an unapplied price never stays behind.
    if (this.step !== 'done') await this.removeOverride();
    this.returnFocus?.focus();
    this.dispatchEvent(
      new CustomEvent('price-gap-repair-close', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private field(key: keyof Draft, label: string): unknown {
    return html`<sl-input
      label=${label}
      inputmode="decimal"
      autocomplete="off"
      data-field=${key}
      .value=${this.draft[key]}
      ?disabled=${this.step !== 'form'}
      @sl-input=${(e: Event) => {
        this.draft = {
          ...this.draft,
          [key]: (e.target as HTMLInputElement).value,
        };
      }}
    ></sl-input>`;
  }

  private renderScope(offer: PriceGapHistorical): unknown {
    const gap = this.gap;
    return html`<dl class="scope">
      <div>
        <dt>Model</dt>
        <dd>${offer.model_alias}</dd>
      </div>
      <div>
        <dt>Provider</dt>
        <dd>${offer.provider ?? 'Unknown'}</dd>
      </div>
      <div>
        <dt>Period</dt>
        <dd>${utc(offer.start)} to ${utc(offer.end)}</dd>
      </div>
      ${
        gap
          ? html`<div>
              <dt>Unpriced requests</dt>
              <dd>${gap.requests.toLocaleString()}</dd>
            </div>`
          : nothing
      }
    </dl>`;
  }

  private renderBody(): unknown {
    const offer = this.offer;
    switch (this.step) {
      case 'loading':
        return html`<p role="status">Loading this price gap…</p>`;
      case 'failed':
        return html`<p role="alert">${this.error}</p>`;
      case 'unavailable':
        return html`<p>
          ${this.gap ? unavailableText(this.gap.historical.reason) : 'This price gap is no longer open.'}
        </p>`;
      default:
        break;
    }
    if (!offer) return nothing;
    const data = this.result ?? this.preview;
    return html`<p>
        Price only these past requests. Later requests for this model are not
        priced by this.
      </p>
      ${this.renderScope(offer)}
      <div class="fields">
        ${this.field('input', 'Input per 1M tokens')}
        ${this.field('output', 'Output per 1M tokens')}
        ${this.field('cached', 'Cached input per 1M tokens')}
        ${this.field('request', 'Per request')}
      </div>
      <p class="meta">USD. Blank is not charged. Zero means free.</p>
      ${data ? repriceFacts(data, utcPlain(offer.start), utcPlain(offer.end)) : nothing}
      ${this.step === 'reviewing' ? html`<p role="status">Reviewing estimates…</p>` : nothing}
      <p class="consequence">
        This changes estimates across the account for these dates. Actual
        charges and budget counters stay as they are.
      </p>
      ${
        this.result
          ? html`<p role="status">
              ${
                this.result.rows_updated == null
                  ? 'Applying in the background. Check Spend shortly.'
                  : html`Applied. ${this.result.rows_updated.toLocaleString()}
                    ${this.result.rows_updated === 1 ? 'estimate' : 'estimates'}
                    updated.`
              }
            </p>`
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
  }

  private renderPrimary(): unknown {
    switch (this.step) {
      case 'form':
      case 'reviewing':
        return html`<sl-button
          slot="footer"
          variant="primary"
          ?loading=${this.step === 'reviewing'}
          @click=${() => void this.review()}
          >Review</sl-button
        >`;
      case 'review':
      case 'applying': {
        const empty =
          !this.preview ||
          this.preview.rows_examined === 0 ||
          this.preview.rows_examined === this.preview.rows_skipped;
        const change = html`<sl-button
          slot="footer"
          ?disabled=${this.step === 'applying'}
          @click=${() => void this.change()}
          >Change price</sl-button
        >`;
        return empty
          ? change
          : html`${change}<sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.step === 'applying'}
                @click=${() => void this.apply()}
                >Apply to past usage</sl-button
              >`;
      }
      case 'failed':
        return html`<sl-button slot="footer" @click=${() => void this.show()}
          >Retry</sl-button
        >`;
      default:
        return nothing;
    }
  }

  render(): unknown {
    if (!this.isOpen) return nothing;
    const busy = this.step === 'reviewing' || this.step === 'applying';
    return html`<sl-dialog
      label="Price past requests"
      open
      @sl-request-close=${(e: Event) => {
        if (busy) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => void this.afterHide(e)}
    >
      ${this.renderBody()}
      <sl-button slot="footer" ?disabled=${busy} @click=${() => this.close()}
        >${this.step === 'done' || this.step === 'unavailable' ? 'Close' : 'Cancel'}</sl-button
      >
      ${this.renderPrimary()}
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'price-gap-repair': PriceGapRepair;
  }
}
