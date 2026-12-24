import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import {
  createModelPriceOverride,
  deleteModelPriceOverride,
  getModelPriceOverrides,
  updateModelPriceOverride,
} from '../api';
import { currentConsoleSession } from '../console-session';
import {
  repricePastUsage,
  SpendReadError,
  type RepricePreview,
} from '../spend-api';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ModelPriceOverride } from '../types';
import { formatLocalDateTime } from '../utils/date';
import { formatUsdExact } from '../utils/money';

/** The model a price is asked for, and the requests it should cover. */
export interface PriceSubject {
  alias: string;
  modelId: string | null;
  provider: string | null;
  /** First and last request without a usable price. */
  firstAt: string;
  lastAt: string;
  /** False when the requests are recorded at $0 instead of without a price. */
  onlyUnpriced: boolean;
}

/** Emitted once the price is in force and past usage is settled. */
export interface PriceSetDetail {
  alias: string;
  text: string;
  /** Put the price back as it was. Absent once past usage was changed. */
  undo?: () => Promise<void>;
}

type Step =
  | 'form'
  | 'saving'
  | 'saved'
  | 'previewing'
  | 'review'
  | 'applying'
  | 'submitted';

type Field = 'input' | 'output' | 'cached' | 'request';

const LABELS: ReadonlyArray<readonly [Field, string]> = [
  ['input', 'Input per 1M tokens'],
  ['output', 'Output per 1M tokens'],
  ['cached', 'Cached input per 1M tokens'],
  ['request', 'Per request'],
];

/** The longest period one reviewed recalculation accepts. */
const REPRICE_WINDOW_MS = 92 * 24 * 3600 * 1000;

/** A nonnegative number, `null` when blank, NaN when it is not a price. */
function amount(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : NaN;
}

/** Totals read before a price changed must not come back as the last answer. */
function pricesChanged(): void {
  currentConsoleSession()?.cache?.invalidate(
    'spend.series',
    'spend.groups',
    'spend.groups.count',
    'spend.work',
    'spend.attention',
    'console.briefing.usage'
  );
}

/**
 * Set the price of one model where the question was asked. Saving stores the
 * account price from the first request it should cover; changing past
 * estimates is a second, separately confirmed step with its own preview.
 */
@customElement('inbox-price-form')
export class InboxPriceForm extends LitElement {
  @property({ attribute: false }) subject!: PriceSubject;

  @state() private step: Step = 'form';
  @state() private draft: Record<Field, string> = {
    input: '',
    output: '',
    cached: '',
    request: '',
  };
  @state() private error = '';
  @state() private preview?: RepricePreview;
  private undo?: () => Promise<void>;
  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        container-type: inline-size;
      }
      form {
        margin: 0;
      }
      .fields {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: var(--sl-spacing-small);
        align-items: end;
        max-width: 44rem;
      }
      @container (max-width: 40rem) {
        .fields {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      sl-input::part(form-control-label) {
        font-size: var(--console-text-meta);
      }
      p {
        margin: var(--sl-spacing-x-small) 0;
        font-size: var(--console-text-body);
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-small);
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-danger-700);
      }
      p:focus {
        outline: none;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base),
        sl-input::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];

  disconnectedCallback(): void {
    this.generation++;
    super.disconnectedCallback();
  }

  /** Focus the first price, when the person asked for the form. */
  async focusFirst(): Promise<void> {
    await this.updateComplete;
    const input = this.renderRoot.querySelector<
      HTMLElement & { updateComplete?: Promise<unknown> }
    >('sl-input');
    await input?.updateComplete;
    input?.focus();
  }

  private live(generation: number): boolean {
    return (
      this.isConnected &&
      generation === this.generation &&
      !currentConsoleSession()?.cache?.disposed
    );
  }

  /** Move focus to the sentence that says what happened. */
  private async said(): Promise<void> {
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement>('[role="status"]')
      ?.focus({ preventScroll: true });
  }

  private cancel(): void {
    this.dispatchEvent(new CustomEvent('price-cancel', { bubbles: true }));
  }

  /** Price values as the server stores them, or why they cannot be saved. */
  private rates():
    | string
    | Pick<
        ModelPriceOverride,
        | 'input_price_per_1k'
        | 'output_price_per_1k'
        | 'cache_read_input_price_per_1k'
        | 'request_price'
      > {
    const [input, output, cached, request] = LABELS.map(([key]) =>
      amount(this.draft[key])
    );
    if ([input, output, cached, request].some((v) => Number.isNaN(v)))
      return 'Prices must be zero or more.';
    if (input === null && output === null && request === null)
      return 'Enter an input, output or per request price.';
    if (!input && !output && !request)
      return 'This is still $0. If the model is free, cancel and answer "Yes, it is free".';
    const per1k = (value: number | null) =>
      value === null ? null : value / 1000;
    return {
      input_price_per_1k: per1k(input),
      output_price_per_1k: per1k(output),
      cache_read_input_price_per_1k: per1k(cached),
      request_price: request,
    };
  }

  private async save(event: Event): Promise<void> {
    event.preventDefault();
    if (this.step !== 'form') return;
    const rates = this.rates();
    if (typeof rates === 'string') {
      this.error = rates;
      return;
    }
    const { alias, modelId, provider, firstAt } = this.subject;
    const generation = this.generation;
    this.step = 'saving';
    this.error = '';
    try {
      // A saved $0 for the same model wins over a new row with an earlier
      // start, so correct that row instead of adding a second one.
      const saved = (
        await getModelPriceOverrides({ modelAlias: alias, activeOnly: true })
      ).find(
        (row) =>
          (row.ai_model_id ?? null) === modelId &&
          (row.provider_name ?? null) === (provider?.toLowerCase() ?? null) &&
          (!row.effective_until || Date.parse(row.effective_until) > Date.now())
      );
      if (!this.live(generation)) return;
      if (saved) {
        const {
          input_price_per_1k,
          output_price_per_1k,
          cache_read_input_price_per_1k,
          request_price,
          effective_from,
        } = saved;
        const late =
          !!effective_from && Date.parse(effective_from) > Date.parse(firstAt);
        await updateModelPriceOverride(saved.id, {
          ...rates,
          ...(late ? { effective_from: firstAt } : {}),
        });
        this.undo = async () => {
          await updateModelPriceOverride(saved.id, {
            input_price_per_1k,
            output_price_per_1k,
            cache_read_input_price_per_1k,
            request_price,
            effective_from,
          });
        };
      } else {
        const created = await createModelPriceOverride({
          ai_model_id: modelId,
          provider_name: provider,
          model_alias: alias,
          currency: 'USD',
          fx_rate_to_usd: null,
          ...rates,
          cache_creation_input_price_per_1k: null,
          price_per_1k: null,
          discount_percent: null,
          prepaid_token_balance: null,
          prepaid_credit_balance_usd: null,
          effective_from: firstAt,
          effective_until: null,
          is_active: true,
          notes: null,
        });
        this.undo = () => deleteModelPriceOverride(created.id);
      }
      if (!this.live(generation)) return;
      pricesChanged();
      this.step = 'saved';
      void this.said();
    } catch (error) {
      if (!this.live(generation)) return;
      this.step = 'form';
      this.error =
        error instanceof Error && error.message
          ? `Not saved. ${error.message}`
          : 'Could not save the price. Try again.';
    }
  }

  /** The exact period of the requests in question, end exclusive. */
  private get window(): { start_date: string; end_date: string } {
    const last = Date.parse(this.subject.lastAt);
    const first = Math.max(
      Date.parse(this.subject.firstAt),
      last - REPRICE_WINDOW_MS + 1000
    );
    return {
      start_date: new Date(first).toISOString(),
      end_date: new Date(last + 1000).toISOString(),
    };
  }

  private async check(): Promise<void> {
    if (this.step !== 'saved') return;
    const generation = this.generation;
    this.step = 'previewing';
    this.error = '';
    try {
      const preview = await repricePastUsage({
        ...this.window,
        only_unpriced: this.subject.onlyUnpriced,
        dry_run: true,
      });
      if (!this.live(generation)) return;
      this.preview = preview;
      this.step = 'review';
      void this.said();
    } catch {
      if (!this.live(generation)) return;
      this.step = 'saved';
      this.error =
        'The price is saved, but past usage could not be checked. Try again.';
    }
  }

  private async apply(): Promise<void> {
    const preview = this.preview;
    if (this.step !== 'review' || !preview?.preview_token) return;
    const generation = this.generation;
    this.step = 'applying';
    this.error = '';
    try {
      const result = await repricePastUsage({
        ...this.window,
        only_unpriced: this.subject.onlyUnpriced,
        dry_run: false,
        preview,
      });
      if (!this.live(generation)) return;
      this.undo = undefined;
      if (result.rows_updated == null) {
        this.step = 'submitted';
        void this.said();
        return;
      }
      this.finish(
        `The price of ${this.subject.alias} is saved and ${result.rows_updated.toLocaleString()} past ${result.rows_updated === 1 ? 'estimate' : 'estimates'} changed.`
      );
    } catch (error) {
      if (!this.live(generation)) return;
      this.preview = undefined;
      this.step = 'saved';
      this.error =
        error instanceof SpendReadError && error.status === 409
          ? 'Past usage changed since it was checked. Check it again.'
          : error instanceof SpendReadError && error.status < 500
            ? 'Past estimates were not changed.'
            : 'It is not known whether past estimates changed. Check Spend before trying again.';
    }
  }

  private finish(text: string): void {
    pricesChanged();
    const undo = this.undo;
    this.dispatchEvent(
      new CustomEvent<PriceSetDetail>('price-set', {
        detail: {
          alias: this.subject.alias,
          text,
          undo:
            undo &&
            (async () => {
              await undo();
              pricesChanged();
            }),
        },
        bubbles: true,
      })
    );
  }

  private keepPast = (): void =>
    this.finish(
      `The price of ${this.subject.alias} is saved. Past estimates stay as they were.`
    );

  private renderSaved(): unknown {
    const checking = this.step === 'previewing';
    return html`<p role="status" tabindex="-1">
        The price is saved. Requests before now are still recorded
        ${this.subject.onlyUnpriced ? 'without a price' : 'at $0'}. Use the new
        price for them too?
      </p>
      <div class="actions">
        <sl-button
          size="small"
          variant="primary"
          ?loading=${checking}
          @click=${() => void this.check()}
          >Check past usage</sl-button
        >
        <sl-button size="small" ?disabled=${checking} @click=${this.keepPast}
          >Leave past usage</sl-button
        >
      </div>`;
  }

  private renderReview(): unknown {
    const data = this.preview!;
    const applying = this.step === 'applying';
    const changed = (data.rows_examined ?? 0) - (data.rows_skipped ?? 0);
    const { start_date, end_date } = this.window;
    return html`<p role="status" tabindex="-1">
        ${
          changed > 0
            ? html`${changed.toLocaleString()} past
              ${changed === 1 ? 'estimate changes' : 'estimates change'} from
              ${data.cost_before == null ? 'no price' : formatUsdExact(data.cost_before)}
              to
              ${data.cost_after == null ? 'an unknown amount' : formatUsdExact(data.cost_after)}
              in total.`
            : this.subject.modelId
              ? 'No past estimate changes with this price.'
              : 'These requests name no model in your list, so their past estimates stay as they are. New requests use the price.'
        }
      </p>
      <p class="meta">
        ${formatLocalDateTime(start_date)} to ${formatLocalDateTime(end_date)}.
        ${
          this.subject.onlyUnpriced
            ? nothing
            : 'Every estimate in this period is worked out again with the prices saved now.'
        }
        Provider charges and budget counters stay as they are.
      </p>
      <div class="actions">
        ${
          changed > 0
            ? html`<sl-button
                size="small"
                variant="primary"
                ?loading=${applying}
                @click=${() => void this.apply()}
                >Apply to past usage</sl-button
              >`
            : nothing
        }
        <sl-button size="small" ?disabled=${applying} @click=${this.keepPast}
          >${changed > 0 ? 'Leave past usage' : 'Done'}</sl-button
        >
      </div>`;
  }

  private renderForm(): unknown {
    const saving = this.step === 'saving';
    return html`<form @submit=${(event: Event) => void this.save(event)}>
      <div class="fields">
        ${LABELS.map(
          ([key, label]) =>
            html`<sl-input
              size="small"
              label=${label}
              inputmode="decimal"
              autocomplete="off"
              data-field=${key}
              .value=${this.draft[key]}
              ?disabled=${saving}
              @sl-input=${(event: Event) => {
                this.draft = {
                  ...this.draft,
                  [key]: (event.target as HTMLInputElement).value,
                };
              }}
              @keydown=${(event: KeyboardEvent) => {
                if (event.key === 'Enter') void this.save(event);
              }}
            ></sl-input>`
        )}
      </div>
      <p class="meta">
        US dollars. Leave a field blank if it is not charged. The price counts
        from ${formatLocalDateTime(this.subject.firstAt)}.
      </p>
      <div class="actions">
        <sl-button
          size="small"
          variant="primary"
          ?loading=${saving}
          @click=${(event: Event) => void this.save(event)}
          >Save price</sl-button
        >
        <sl-button size="small" ?disabled=${saving} @click=${this.cancel}
          >Cancel</sl-button
        >
      </div>
    </form>`;
  }

  render(): unknown {
    if (!this.subject) return nothing;
    const body =
      this.step === 'form' || this.step === 'saving'
        ? this.renderForm()
        : this.step === 'saved' || this.step === 'previewing'
          ? this.renderSaved()
          : this.step === 'submitted'
            ? html`<p role="status" tabindex="-1">
                  The price is saved. Past usage is changing in the background.
                </p>
                <div class="actions">
                  <sl-button
                    size="small"
                    @click=${() => this.finish(`The price of ${this.subject.alias} is saved. Past usage is changing in the background.`)}
                    >Done</sl-button
                  >
                </div>`
            : this.renderReview();
    return html`${body}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-price-form': InboxPriceForm;
  }
}
