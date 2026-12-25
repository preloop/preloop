import { disclose } from '../console-motion';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  dismissAttentionItem,
  getAttentionDismissals,
  restoreAttentionItem,
  type AttentionDismissal,
} from '../api';
import { INBOX_CHANGED_EVENT, refreshInboxCount } from '../console-inbox-item';
import {
  currentConsoleSession,
  forgetKept,
  readKept,
} from '../console-session';
import { readPriceGaps, type PriceGap } from '../price-gap-api';
import consoleStyles from '../styles/console-styles.css?inline';
import type { GatewayUsageByModel } from '../types';
import { dismissalHidesFingerprint } from '../utils/attention';
import { formatLocalDateTime } from '../utils/date';
import './inbox-price-form';
import type {
  InboxPriceForm,
  PriceSetDetail,
  PriceSubject,
} from './inbox-price-form';

/** Rows shown before "Show all". */
const FIRST_ROWS = 10;

/** One model whose requests are recorded at exactly $0. */
interface ZeroRow {
  alias: string;
  /** Item that stores this model's answer, named by the server. */
  itemId: string;
  requests: number;
  providers: string[];
  modelId: string | null;
  lastAt: string;
  /** Newest request at $0. Later priced requests do not move it. */
  lastZeroAt: string;
}

interface Receipt {
  text: string;
  undo?: () => Promise<void>;
}

/** Asks the page to open "Apply to past usage" from this date (YYYY-MM-DD). */
export type ApplyPastEvent = CustomEvent<{ since: string }>;

/**
 * The models whose spend cannot be trusted: no price at all, or recorded at
 * $0. Each row carries the form that fixes it, so nobody has to find the
 * model somewhere else first.
 */
@customElement('spend-pricing-models')
export class SpendPricingModels extends LitElement {
  /** Usage per model for the chosen period. Undefined while it loads. */
  @property({ attribute: false }) usage?: GatewayUsageByModel[];
  /** The period's usage could not be read; its error is shown by the page. */
  @property({ type: Boolean }) usageFailed = false;
  @property() periodStart = '';
  @property() periodEnd = '';
  /** Model records this account may price. */
  @property({ attribute: false }) ownModels: ReadonlySet<string> = new Set();
  /** The server stores account prices and this person may change them. */
  @property({ type: Boolean }) canSetPrice = false;
  /** This person may answer for the account that a model is free. */
  @property({ type: Boolean }) canAccept = false;
  /** This person may recalculate past estimates. */
  @property({ type: Boolean }) canApplyPast = false;
  /** Open the first form, for a link that asked to fix a missing price. */
  @property({ type: Boolean }) openFirst = false;

  @state() private gaps?: PriceGap[];
  @state() private gapsComplete = true;
  @state() private gapsFailed = false;
  /** What the account answered about models and other notices. */
  @state() private answers: AttentionDismissal[] = [];
  @state() private open = '';
  @state() private receipts = new Map<string, Receipt>();
  @state() private error = '';
  @state() private busy = '';
  @state() private all = new Set<string>();
  private reads = new AbortController();
  private opened = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }
      h2 {
        margin: 0 0 var(--sl-spacing-2x-small);
        font-size: var(--console-text-body);
        font-weight: var(--sl-font-weight-semibold);
      }
      ul {
        list-style: none;
        margin: var(--sl-spacing-x-small) 0 0;
        padding: 0;
        border-top: 1px solid var(--console-hairline);
      }
      li {
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      .what {
        flex: 1 1 16rem;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      p {
        margin: 0;
      }
      p,
      li {
        font-size: var(--console-text-body);
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      inbox-price-form {
        margin-top: var(--sl-spacing-small);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.reads = new AbortController();
    void this.loadGaps();
    void this.loadFree();
  }

  disconnectedCallback(): void {
    this.reads.abort();
    super.disconnectedCallback();
  }

  private async loadGaps(): Promise<void> {
    const { signal } = this.reads;
    this.gapsFailed = false;
    try {
      // A person's own dismissal hides the notice, not the missing price.
      const read = readKept(
        { resource: 'pricing.gaps' },
        (inner) => readPriceGaps({ includeDismissed: true, signal: inner }),
        signal
      );
      if (read.hit && !this.gaps) {
        this.gaps = read.hit.value.items;
        this.gapsComplete = read.hit.value.complete;
      }
      const page = await read.refresh;
      if (signal.aborted) return;
      this.gaps = page.items;
      this.gapsComplete = page.complete;
    } catch {
      if (!signal.aborted) this.gapsFailed = true;
    }
  }

  private settled = false;

  /** Both lists have their height: the page may draw what follows them. */
  private settle(): void {
    if (
      this.settled ||
      (!this.gaps && !this.gapsFailed) ||
      (!this.usage && !this.usageFailed)
    )
      return;
    this.settled = true;
    this.dispatchEvent(new CustomEvent('models-settled'));
  }

  private async loadFree(): Promise<void> {
    const { signal } = this.reads;
    try {
      const rows = await getAttentionDismissals(signal);
      if (signal.aborted || !Array.isArray(rows)) return;
      this.answers = rows;
    } catch {
      // The question is asked again; the answer is not lost.
    }
  }

  /** The answer for this model only. */
  private ownAnswer(row: ZeroRow): AttentionDismissal | undefined {
    return this.answers.find((answer) => answer.item_id === row.itemId);
  }

  /** Older answers that accepted this model together with others. */
  private setAnswers(row: ZeroRow): AttentionDismissal[] {
    return this.answers.filter(
      (answer) =>
        answer.reason === 'expected' &&
        answer.zero_price_models?.some((model) => model.model === row.alias)
    );
  }

  private isFree(row: ZeroRow): boolean {
    return (
      this.ownAnswer(row)?.reason === 'expected' ||
      this.setAnswers(row).length > 0
    );
  }

  /** Fixed, for example with a price, and no newer request was at $0. */
  private isFixed(row: ZeroRow): boolean {
    const answer = this.ownAnswer(row);
    return (
      answer?.reason === 'fixed' &&
      dismissalHidesFingerprint(
        answer,
        `zero:${row.alias}`,
        new Date(),
        row.lastZeroAt
      )
    );
  }

  private get zeroRows(): ZeroRow[] {
    const rows = new Map<string, ZeroRow>();
    const shared = new Set<string>();
    for (const usage of this.usage ?? []) {
      const count = usage.zero_priced_request_count ?? 0;
      const alias = usage.model_alias ?? '';
      if (!count || !alias) continue;
      const own =
        usage.ai_model_id && this.ownModels.has(usage.ai_model_id)
          ? usage.ai_model_id
          : null;
      const row = rows.get(alias);
      if (!row) {
        rows.set(alias, {
          alias,
          itemId: usage.zero_price_item_id ?? '',
          requests: count,
          providers: usage.provider_name ? [usage.provider_name] : [],
          modelId: own,
          lastAt: usage.last_request_at ?? this.periodEnd,
          lastZeroAt: usage.zero_priced_last_at ?? usage.last_request_at ?? '',
        });
        continue;
      }
      row.requests += count;
      if (row.modelId !== own) shared.add(alias);
      if (usage.provider_name && !row.providers.includes(usage.provider_name))
        row.providers.push(usage.provider_name);
      if ((usage.zero_priced_last_at ?? '') > row.lastZeroAt)
        row.lastZeroAt = usage.zero_priced_last_at!;
      if ((usage.last_request_at ?? '') > row.lastAt)
        row.lastAt = usage.last_request_at!;
    }
    // Several records answered to this name, so the price is for the name.
    for (const alias of shared) rows.get(alias)!.modelId = null;
    return [...rows.values()].sort((a, b) => b.requests - a.requests);
  }

  protected updated(): void {
    this.settle();
    if (this.opened || !this.openFirst || !this.canSetPrice || !this.gaps)
      return;
    this.opened = true;
    const first = this.gaps.find((gap) => gap.cause !== 'priced_since');
    if (first) void this.openForm('gap:' + first.model_alias);
  }

  private async openForm(key: string): Promise<void> {
    this.open = key;
    this.error = '';
    await this.updateComplete;
    await this.renderRoot
      .querySelector<InboxPriceForm>('inbox-price-form')
      ?.focusFirst();
  }

  private async focusRow(key: string, selector: string): Promise<void> {
    await this.updateComplete;
    [...this.renderRoot.querySelectorAll<HTMLElement>('li')]
      .find((row) => row.dataset.key === key)
      ?.querySelector<HTMLElement>(selector)
      ?.focus();
  }

  private say(key: string, receipt: Receipt): void {
    this.receipts = new Map(this.receipts).set(key, receipt);
    this.error = '';
    void this.focusRow(key, '[role="status"]');
  }

  private changed(): void {
    forgetKept('pricing.gaps');
    currentConsoleSession()?.cache?.invalidate(
      'console.inbox',
      'console.inbox.count',
      'console.home.inbox',
      'spend.attention'
    );
    void refreshInboxCount();
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
  }

  private priced(key: string, detail: PriceSetDetail): void {
    this.open = '';
    this.say(key, { text: detail.text, undo: detail.undo });
    this.changed();
    this.dispatchEvent(new CustomEvent('price-saved'));
  }

  private async accept(row: ZeroRow): Promise<void> {
    const key = 'zero:' + row.alias;
    if (this.busy) return;
    this.busy = key;
    this.error = '';
    try {
      await this.saveFree(row.itemId, row.alias);
      this.changed();
      void this.focusRow(key, '[data-ask]');
    } catch {
      this.error = `Your answer about ${row.alias} was not saved. Try again.`;
    } finally {
      this.busy = '';
    }
  }

  private async saveFree(itemId: string, alias: string): Promise<void> {
    const saved = await dismissAttentionItem(itemId, {
      fingerprint: `zero:${alias}`,
      reason: 'expected',
    });
    this.answers = [
      ...this.answers.filter((answer) => answer.item_id !== itemId),
      { ...saved, item_id: itemId, reason: 'expected' },
    ];
  }

  private async forget(itemId: string): Promise<void> {
    await restoreAttentionItem(itemId);
    this.answers = this.answers.filter((answer) => answer.item_id !== itemId);
  }

  private async ask(row: ZeroRow): Promise<void> {
    const key = 'zero:' + row.alias;
    if (this.busy) return;
    this.busy = key;
    this.error = '';
    try {
      // An older answer covers several models. The others keep theirs.
      for (const answer of this.setAnswers(row)) {
        for (const other of answer.zero_price_models ?? [])
          if (
            other.model !== row.alias &&
            !this.answers.some(
              (own) =>
                own.item_id === other.item_id && own.reason === 'expected'
            )
          )
            await this.saveFree(other.item_id, other.model);
        await this.forget(answer.item_id);
      }
      if (this.ownAnswer(row)) await this.forget(row.itemId);
      this.changed();
      void this.focusRow(key, '[data-free]');
    } catch {
      this.error = `${row.alias} is still marked as free. Try again.`;
    } finally {
      this.busy = '';
    }
  }

  private async undo(key: string): Promise<void> {
    const receipt = this.receipts.get(key);
    if (!receipt?.undo || this.busy) return;
    this.busy = key;
    try {
      await receipt.undo();
      const receipts = new Map(this.receipts);
      receipts.delete(key);
      this.receipts = receipts;
      this.error = '';
      this.changed();
      this.dispatchEvent(new CustomEvent('price-saved'));
      void this.loadGaps();
      void this.focusRow(key, '[data-fix]');
    } catch {
      this.error = 'The price could not be put back. Check the list below.';
    } finally {
      this.busy = '';
    }
  }

  private applyPast(gap: PriceGap): void {
    this.dispatchEvent(
      new CustomEvent('apply-past', {
        detail: { since: gap.first_at.slice(0, 10) },
      })
    );
  }

  private renderReceipt(key: string, receipt: Receipt): unknown {
    return html`<p role="status" tabindex="-1">${receipt.text}</p>
      ${
        receipt.undo
          ? html`<div class="actions">
              <sl-button
                size="small"
                ?loading=${this.busy === key}
                @click=${() => void this.undo(key)}
                >Undo</sl-button
              >
            </div>`
          : nothing
      }`;
  }

  private renderForm(key: string, subject: PriceSubject): unknown {
    return disclose(
      this.open === key,
      () =>
        html`<inbox-price-form
          .subject=${subject}
          @price-cancel=${() => {
            this.open = '';
            void this.focusRow(key, '[data-fix]');
          }}
          @price-set=${(event: CustomEvent<PriceSetDetail>) =>
            this.priced(key, event.detail)}
        ></inbox-price-form>`
    );
  }

  private setPriceButton(key: string, alias: string): unknown {
    if (!this.canSetPrice || this.open === key) return nothing;
    return html`<sl-button
      size="small"
      data-fix
      aria-label=${`Set a price for ${alias}`}
      @click=${() => void this.openForm(key)}
      >Set price</sl-button
    >`;
  }

  private renderGap(gap: PriceGap): unknown {
    const key = 'gap:' + gap.model_alias;
    const receipt = this.receipts.get(key);
    const past = gap.cause === 'priced_since';
    const count = `${gap.requests.toLocaleString()} ${gap.requests === 1 ? 'request' : 'requests'}`;
    return html`<li data-key=${key}>
      <div class="row">
        ${
          receipt
            ? this.renderReceipt(key, receipt)
            : html`<div class="what">
                  <strong>${gap.model_alias}</strong>
                  <p class="meta">
                    ${gap.providers.length ? gap.providers.join(', ') + ' · ' : nothing}${count}
                    without a price, last ${formatLocalDateTime(gap.last_at)}.
                    ${past ? 'It has a price now. Past requests do not use it yet.' : nothing}
                  </p>
                </div>
                <div class="actions">
                  ${
                    past
                      ? this.canApplyPast
                        ? html`<sl-button
                            size="small"
                            aria-label=${`Apply the price of ${gap.model_alias} to past usage`}
                            @click=${() => this.applyPast(gap)}
                            >Apply to past usage</sl-button
                          >`
                        : nothing
                      : this.setPriceButton(key, gap.model_alias)
                  }
                </div>`
        }
      </div>
      ${this.renderForm(key, {
        alias: gap.model_alias,
        modelId: gap.editor.available ? gap.editor.ai_model_id : null,
        provider: gap.providers.length === 1 ? gap.providers[0] : null,
        firstAt: gap.first_at,
        lastAt: gap.last_at,
        onlyUnpriced: true,
      })}
    </li>`;
  }

  private renderZero(row: ZeroRow): unknown {
    const key = 'zero:' + row.alias;
    const receipt = this.receipts.get(key);
    const free = this.isFree(row);
    const fixed = !free && this.isFixed(row);
    return html`<li data-key=${key}>
      <div class="row">
        ${
          receipt
            ? this.renderReceipt(key, receipt)
            : html`<div class="what">
                  <strong>${row.alias}</strong>
                  <p class="meta">
                    ${row.providers.length ? row.providers.join(', ') + ' · ' : nothing}${row.requests.toLocaleString()}
                    ${row.requests === 1 ? 'request' : 'requests'} at $0.
                    ${free ? 'Marked as free.' : fixed ? 'Marked as fixed, and no request was at $0 since.' : 'Is it free for you?'}
                  </p>
                </div>
                <div class="actions">
                  ${
                    !this.canAccept || !row.itemId
                      ? nothing
                      : free || fixed
                        ? html`<sl-button
                            size="small"
                            data-ask
                            ?loading=${this.busy === key}
                            aria-label=${`Ask about ${row.alias} again`}
                            @click=${() => void this.ask(row)}
                            >Ask again</sl-button
                          >`
                        : html`<sl-button
                            size="small"
                            data-free
                            ?loading=${this.busy === key}
                            aria-label=${`Yes, ${row.alias} is free`}
                            @click=${() => void this.accept(row)}
                            >Yes, it is free</sl-button
                          >`
                  }
                  ${this.setPriceButton(key, row.alias)}
                </div>`
        }
      </div>
      ${this.renderForm(key, {
        alias: row.alias,
        modelId: row.modelId,
        provider: row.providers.length === 1 ? row.providers[0] : null,
        firstAt: this.periodStart,
        lastAt: row.lastAt,
        onlyUnpriced: false,
      })}
    </li>`;
  }

  private renderList<T>(
    name: string,
    rows: readonly T[],
    row: (item: T) => unknown
  ): unknown {
    const shown = this.all.has(name) ? rows : rows.slice(0, FIRST_ROWS);
    return html`<ul>
        ${shown.map(row)}
      </ul>
      ${
        shown.length < rows.length
          ? html`<sl-button
              size="small"
              variant="text"
              @click=${() => (this.all = new Set(this.all).add(name))}
              >Show all ${rows.length}</sl-button
            >`
          : nothing
      }`;
  }

  render(): unknown {
    const zero = this.zeroRows;
    const gaps = this.gaps;
    return html`${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <section aria-labelledby="missing">
        <h2 id="missing">Models without a price</h2>
        ${
          this.gapsFailed
            ? html`<p role="alert">
                Could not load the models without a price.
                <sl-button size="small" @click=${() => void this.loadGaps()}
                  >Retry</sl-button
                >
              </p>`
            : !gaps
              ? html`<p class="meta" role="status">Loading…</p>`
              : gaps.length
                ? html`<p class="meta">
                      Their requests count for nothing in spend and budgets.
                    </p>
                    ${this.renderList('gaps', gaps, (gap) => this.renderGap(gap))}
                    ${
                      this.gapsComplete
                        ? nothing
                        : html`<p class="meta">
                            More models have no price. The most used are listed.
                          </p>`
                    }`
                : html`<p class="meta">Every model used has a price.</p>`
        }
      </section>
      <section aria-labelledby="zero" ?hidden=${!gaps && !this.gapsFailed}>
        <h2 id="zero">Models recorded at $0</h2>
        ${
          !this.usage
            ? this.usageFailed
              ? nothing
              : html`<p class="meta" role="status">Loading…</p>`
            : zero.length
              ? html`<p class="meta">
                    Right for a free model, wrong for a price nobody entered.
                    Requests a subscription covers are not counted.
                  </p>
                  ${this.renderList('zero', zero, (row) => this.renderZero(row))}`
              : html`<p class="meta">
                  No model was recorded at $0 in this period.
                </p>`
        }
      </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'spend-pricing-models': SpendPricingModels;
  }
}
