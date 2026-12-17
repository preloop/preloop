import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import { extractErrorMessage, fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { ModelPriceOverride, ModelPriceOverrideCreate } from '../types';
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
  | 'checking'
  | 'confirm'
  | 'saving'
  | 'previewing'
  | 'review'
  | 'applying'
  | 'done'
  | 'saved'
  | 'failed';

/** A save the server refused: nothing was stored. */
class SaveRefused extends Error {}

/**
 * Create the account price override. A 4xx reply is a refusal; no reply,
 * a timeout or a 5xx leaves the outcome unknown and is reported as such.
 */
async function saveOverride(
  data: ModelPriceOverrideCreate
): Promise<ModelPriceOverride> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/pricing-overrides',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (response.status >= 400 && response.status < 500) {
    const body = await response.json().catch(() => ({}));
    throw new SaveRefused(extractErrorMessage(body, 'The price was refused.'));
  }
  if (!response.ok) throw new Error('unknown outcome');
  return response.json();
}

/** Where a saved price can be checked or removed again. */
const OVERRIDES_PLACE = 'Spend settings > Price overrides';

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
    case 'shared_model':
      return 'This is a built-in model shared by the instance. An account price cannot be set for it, so past estimates stay as they are.';
    case 'attribution_uncertain':
      return 'These requests do not name their model record, so a price cannot be matched to them with certainty.';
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
 * Price the exact past period of one unpriced model of this account whose
 * requests name it by id. Three separate steps, each confirmed: the rates
 * and period are reviewed locally with no write; Save historical price
 * stores an account price override for that model, provider, alias and UTC
 * window only; Apply to past usage then sends the server's dry-run preview
 * token. Nothing is written on Review, Change price or Cancel, and nothing
 * is removed automatically: a saved price is reported as saved, with where
 * to remove it.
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

  /** The override saved by Save historical price in this dialog. */
  private savedId: string | null = null;
  /** The save may have reached the server without a reply. */
  private saveUncertain = false;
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
    this.savedId = null;
    this.saveUncertain = false;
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

  /**
   * Re-read the server's offer and check it still names the same model,
   * provider, alias and period. Reads only.
   */
  private async freshOffer(): Promise<PriceGapHistorical | 'changed'> {
    const shown = this.offer;
    const gaps = await listPriceGaps({ includeDismissed: true });
    const gap = gaps.find((g) => g.id === this.gapId) ?? null;
    const now = gap?.historical;
    if (
      !shown ||
      !gap ||
      !now?.available ||
      now.ai_model_id !== shown.ai_model_id ||
      now.provider !== shown.provider ||
      now.model_alias !== shown.model_alias ||
      now.start !== shown.start ||
      now.end !== shown.end
    ) {
      this.gap = gap;
      return 'changed';
    }
    return now;
  }

  /** Check the rates and the offer; nothing is written. */
  private async review(): Promise<void> {
    const rates = this.rates();
    if (!this.offer || typeof rates === 'string') {
      this.error = typeof rates === 'string' ? rates : '';
      return;
    }
    const epoch = this.epoch;
    this.step = 'checking';
    this.error = '';
    try {
      const offer = await this.freshOffer();
      if (epoch !== this.epoch) return;
      if (offer === 'changed') {
        this.step = this.gap?.historical.available ? 'form' : 'unavailable';
        this.error = 'This price gap changed. Check the model and dates again.';
        return;
      }
      this.step = 'confirm';
    } catch {
      if (epoch !== this.epoch) return;
      this.error = 'Could not check this price gap. Nothing was saved.';
      this.step = 'form';
    }
  }

  /** The one write that stores the price, after its own confirmation. */
  private async save(): Promise<void> {
    const rates = this.rates();
    if (!this.offer || typeof rates === 'string' || this.savedId) return;
    const epoch = this.epoch;
    this.step = 'saving';
    this.error = '';
    let offer: PriceGapHistorical | 'changed';
    try {
      offer = await this.freshOffer();
    } catch {
      if (epoch !== this.epoch) return;
      this.error = 'Could not check this price gap. Nothing was saved.';
      this.step = 'confirm';
      return;
    }
    if (epoch !== this.epoch) return;
    if (offer === 'changed' || offer.ai_model_id === null) {
      this.step = this.gap?.historical.available ? 'form' : 'unavailable';
      this.error = 'This price gap changed. Nothing was saved.';
      return;
    }
    try {
      const saved = await saveOverride({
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
      this.savedId = saved.id;
    } catch (error) {
      // A refusal with a reason was not saved; anything else may have been.
      const refused = error instanceof SaveRefused;
      this.saveUncertain = !refused;
      if (epoch !== this.epoch) return;
      this.error = refused
        ? `Not saved. ${(error as Error).message}`
        : `It is not known whether the price was saved. Check ${OVERRIDES_PLACE} before saving again.`;
      this.step = refused ? 'confirm' : 'saved';
      return;
    }
    // Saved, even if the dialog has closed since: the close says so.
    if (epoch !== this.epoch) return;
    await this.previewPast();
  }

  /** The server's dry run over the exact window; reads only. */
  private async previewPast(): Promise<void> {
    const offer = this.offer;
    if (!offer || !this.savedId) return;
    const epoch = this.epoch;
    this.step = 'previewing';
    this.error = '';
    try {
      const preview = await repricePastUsage({
        start_date: offer.start,
        end_date: offer.end,
        only_unpriced: true,
        dry_run: true,
      });
      if (epoch !== this.epoch) return;
      this.preview = preview;
      this.step = 'review';
    } catch {
      if (epoch !== this.epoch) return;
      this.error =
        'The price is saved, but the preview of past estimates could not load.';
      this.step = 'saved';
    }
  }

  /** Apply the reviewed recalculation with its preview token. */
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
      this.preview = null;
      if (error instanceof SpendReadError && error.status === 409) {
        // The estimates moved since the preview: preview again.
        this.error = 'Past estimates changed since the preview. Preview again.';
      } else if (error instanceof SpendReadError && error.status < 500) {
        this.error = 'Past estimates were not changed.';
      } else {
        this.error =
          'It is not known whether past estimates changed. Check Spend before applying again.';
      }
      this.step = 'saved';
    }
  }

  /** Back to the rates before anything is saved. */
  private change(): void {
    if (this.savedId) return;
    this.step = 'form';
    this.error = '';
  }

  private close(): void {
    if (this.dialog) this.dialog.open = false;
  }

  private afterHide(event: Event): void {
    if (event.target !== event.currentTarget) return;
    this.epoch++;
    this.isOpen = false;
    this.returnFocus?.focus();
    this.dispatchEvent(
      new CustomEvent('price-gap-repair-close', {
        bubbles: true,
        composed: true,
        detail: { saved: Boolean(this.savedId) || this.saveUncertain },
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
    const editing = this.step === 'form' || this.step === 'checking';
    const saved = Boolean(this.savedId);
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
      ${
        editing
          ? html`<p class="meta">Review saves nothing.</p>`
          : this.step === 'confirm' || this.step === 'saving'
            ? html`<p class="consequence" data-testid="save-consequence">
                Save historical price adds an account price for this model and
                provider for exactly this period. It is used for every request
                of the account in this period once past estimates are
                recalculated, which is a separate step. Actual charges and
                budget counters stay as they are.
              </p>`
            : nothing
      }
      ${
        saved && this.step !== 'done'
          ? html`<p role="status" data-testid="price-saved">
              The historical price is saved. Past estimates change only when you
              apply it. To undo, remove it under ${OVERRIDES_PLACE}.
            </p>`
          : nothing
      }
      ${this.step === 'previewing' ? html`<p role="status">Previewing past estimates…</p>` : nothing}
      ${data ? repriceFacts(data, utcPlain(offer.start), utcPlain(offer.end)) : nothing}
      ${
        this.step === 'review' || this.step === 'applying'
          ? html`<p class="consequence">
              Apply to past usage changes estimates across the account for these
              dates. Actual charges and budget counters stay as they are.
            </p>`
          : nothing
      }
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
      case 'checking':
        return html`<sl-button
          slot="footer"
          variant="primary"
          ?loading=${this.step === 'checking'}
          @click=${() => void this.review()}
          >Review</sl-button
        >`;
      case 'confirm':
      case 'saving':
        return html`<sl-button
            slot="footer"
            ?disabled=${this.step === 'saving'}
            @click=${() => this.change()}
            >Change price</sl-button
          ><sl-button
            slot="footer"
            variant="primary"
            ?loading=${this.step === 'saving'}
            @click=${() => void this.save()}
            >Save historical price</sl-button
          >`;
      case 'review':
      case 'applying': {
        const empty =
          !this.preview ||
          this.preview.rows_examined === 0 ||
          this.preview.rows_examined === this.preview.rows_skipped;
        return empty
          ? nothing
          : html`<sl-button
              slot="footer"
              variant="primary"
              ?loading=${this.step === 'applying'}
              @click=${() => void this.apply()}
              >Apply to past usage</sl-button
            >`;
      }
      case 'saved':
        return this.savedId
          ? html`<sl-button
              slot="footer"
              @click=${() => void this.previewPast()}
              >Preview again</sl-button
            >`
          : nothing;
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
    const busy = this.step === 'saving' || this.step === 'applying';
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
        >${
          this.step === 'done' ||
          this.step === 'unavailable' ||
          this.savedId ||
          this.saveUncertain
            ? 'Close'
            : 'Cancel'
        }</sl-button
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
