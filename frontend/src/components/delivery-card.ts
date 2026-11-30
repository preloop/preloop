import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatRelativeTime } from './relative-time-label';
import { overviewCardStyles } from './overview-card-styles';
import './pulse-histogram.ts';
import { periodChangeShort, periodDeltaText } from '../utils/period-delta';
import {
  outputActionLabel,
  outputKindLabel,
  type OutputKind,
  type OverviewPulse,
  type PulseDeliveryCounts,
  type PulseOutput,
} from '../overview-pulse-api';

/** Drill-down rows shown before "Show all". */
export const DELIVERY_PREVIEW_ROWS = 5;

export const NO_OUTPUTS = 'No agent outputs recorded this period.';
export const NO_SOURCE = 'No delivery source connected';

const KINDS: { kind: OutputKind; key: keyof PulseDeliveryCounts }[] = [
  { kind: 'pull_request', key: 'pull_requests' },
  { kind: 'merge_request', key: 'merge_requests' },
  { kind: 'issue', key: 'issues' },
  { kind: 'artifact', key: 'artifacts' },
];

/**
 * Delivery: how much work the fleet handed over, in the Usage card's shape.
 *
 * One headline ("N outputs"), a compact histogram over the page range, the
 * count per kind (PRs, MRs, issues, published files), each of which filters
 * the rows under it, and rows that name the object, what was done to it,
 * which agent did it and where it lives. Every object counts once in the
 * window: a PR opened and merged is one output. A kind with no outputs is
 * left out rather than printed as a zero.
 */
@customElement('delivery-card')
export class DeliveryCard extends LitElement {
  @property({ attribute: false }) pulse: OverviewPulse | null = null;
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) failed = false;
  @property({ type: String }) rangePhrase = '';
  /**
   * False when nothing can report an output: no tracker and no agent or
   * flow on the account. A zero then means "not measured", and the card says
   * so with the way to connect one.
   */
  @property({ type: Boolean }) hasSource = true;
  /**
   * The Usage card's range key ("this-month"), for the comparison label:
   * Delivery compares with the same previous window Usage does.
   */
  @property({ type: String }) timeRange = '';

  @state() private kind: OutputKind | null = null;
  @state() private expanded = false;
  @state() private open = false;

  static styles = [
    unsafeCSS(consoleStyles),
    overviewCardStyles,
    css`
      /* The Usage card's delta: information, not an alarm, so no colour. */
      .delta,
      .kind-delta {
        color: var(--console-meta-color);
        font-size: 0.8125rem;
        font-variant-numeric: tabular-nums;
      }

      .delta {
        margin-top: var(--sl-spacing-2x-small);
      }

      .kind-delta {
        margin-left: 0.3em;
      }
    `,
  ];

  /** The previous window's counts, when the response carries them. */
  private get prior(): PulseDeliveryCounts | null {
    return this.pulse?.delivery.prior ?? null;
  }

  /** "▲ 20% vs prior month" under the headline, as on the Usage card. */
  private renderDelta() {
    const delivery = this.pulse?.delivery;
    const prior = this.prior;
    if (!delivery || !prior) return nothing;
    const text = periodDeltaText(delivery.total, prior.total, this.timeRange);
    return text
      ? html`<div class="delta" data-testid="delivery-delta">${text}</div>`
      : nothing;
  }

  private toggleKind(kind: OutputKind): void {
    this.kind = this.kind === kind ? null : kind;
    this.expanded = false;
  }

  get rows(): PulseOutput[] {
    const items = this.pulse?.delivery.items ?? [];
    return this.kind ? items.filter((item) => item.kind === this.kind) : items;
  }

  private renderCounts() {
    const delivery = this.pulse?.delivery;
    if (!delivery) return nothing;
    const present = KINDS.filter(({ key }) => Number(delivery[key]) > 0);
    if (present.length === 0) return nothing;
    const prior = this.prior;
    return html`<div class="figures" data-testid="delivery-counts">
      ${present.map(({ kind, key }, index) => {
        const count = Number(delivery[key]);
        // The same change, against the same window, as the headline; the
        // "vs prior month" is said once, under the headline.
        const change = prior
          ? periodChangeShort(count, Number(prior[key]))
          : null;
        return html`${index > 0 ? html`<span class="sep">·</span>` : nothing}
          <span>
            <button
              type="button"
              class="link-button"
              aria-pressed=${this.kind === kind ? 'true' : 'false'}
              @click=${() => this.toggleKind(kind)}
            >
              ${count.toLocaleString()} ${outputKindLabel(kind, count)}</button
            >${
              change
                ? html`<span
                    class="kind-delta"
                    data-testid="delivery-kind-delta"
                    >${change}</span
                  >`
                : nothing
            }
          </span>`;
      })}
    </div>`;
  }

  private renderRow(item: PulseOutput) {
    const external = item.url?.startsWith('https://');
    const subject = item.url
      ? html`<a
          class="row-link row-primary"
          href=${item.url}
          target=${external ? '_blank' : nothing}
          rel=${external ? 'noopener noreferrer' : nothing}
          title=${item.subject}
          >${item.subject}</a
        >`
      : html`<span class="row-primary" title=${item.subject}
          >${item.subject}</span
        >`;
    return html`<div class="output-row" data-kind=${item.kind}>
      <div class="output-main">
        ${subject}
        <span class="output-when">${formatRelativeTime(item.at)}</span>
      </div>
      <div class="output-meta">
        ${outputActionLabel(item.action)}
        ${outputKindLabel(item.kind)}${
          item.agent ? html` · ${item.agent}` : nothing
        }
      </div>
    </div>`;
  }

  private renderRows() {
    const rows = this.rows;
    if (rows.length === 0) return nothing;
    const shown = this.expanded ? rows : rows.slice(0, DELIVERY_PREVIEW_ROWS);
    const more = rows.length - shown.length;
    return html`
      <button
        type="button"
        class="link-button detail-toggle"
        aria-expanded=${this.open ? 'true' : 'false'}
        aria-controls="delivery-detail"
        @click=${() => (this.open = !this.open)}
      >
        ${this.open ? 'Hide outputs' : 'Show outputs'}
      </button>
      <div
        id="delivery-detail"
        class="detail outputs ${this.open ? 'open' : ''}"
        data-testid="delivery-rows"
      >
        ${repeat(
          shown,
          (item) => `${item.kind}:${item.subject}:${item.at}`,
          (item) => this.renderRow(item)
        )}
        ${
          more > 0
            ? html`<button
                type="button"
                class="link-button show-all"
                @click=${() => (this.expanded = true)}
              >
                Show ${more} more
              </button>`
            : nothing
        }
      </div>
    `;
  }

  private renderBody() {
    const delivery = this.pulse?.delivery;
    if (this.failed && !delivery) {
      return html`<div class="empty-line" data-testid="delivery-unavailable">
        Unavailable
      </div>`;
    }
    if (!delivery) {
      // The headline, its label and delta, and the chart with its axis: the
      // card's final height, so nothing below it moves when the data lands.
      return html`<div>
          <sl-skeleton
            effect="none"
            style="width: 45%; height: 2.2rem;"
          ></sl-skeleton>
          <sl-skeleton
            effect="none"
            style="width: 35%; height: 0.85rem; margin-top: var(--sl-spacing-2x-small);"
          ></sl-skeleton>
        </div>
        <sl-skeleton
          effect="none"
          style="width: 100%; height: var(--overview-chart-height-bare);"
        ></sl-skeleton>`;
    }
    if (delivery.total === 0) {
      return this.hasSource
        ? html`<div class="empty-line" data-testid="delivery-empty">
            ${NO_OUTPUTS}
          </div>`
        : html`<div class="empty-line" data-testid="delivery-no-source">
            ${NO_SOURCE} ·
            <a href="/console/trackers">Connect a tracker</a>
          </div>`;
    }
    const total = delivery.total;
    return html`
      <div>
        <div class="primary-value" data-testid="delivery-total">
          ${total.toLocaleString()}${delivery.truncated ? '+' : ''}
        </div>
        <div class="primary-label">
          output${total === 1 ? '' : 's'} · ${this.rangePhrase}
        </div>
        ${this.renderDelta()}
      </div>
      <pulse-histogram
        data-testid="delivery-histogram"
        .label=${`Agent outputs per ${this.pulse?.granularity ?? 'day'} ${this.rangePhrase}`}
        .series=${[
          {
            name: 'Outputs',
            values: delivery.buckets,
            color: '--sl-color-primary-500',
          },
        ]}
        .starts=${this.pulse?.buckets ?? []}
        .granularity=${this.pulse?.granularity ?? 'day'}
      ></pulse-histogram>
      ${this.renderCounts()} ${this.renderRows()}
    `;
  }

  render() {
    return html`
      <sl-card class="content-card">
        <div slot="header" class="card-head">
          <div class="title">Delivery</div>
        </div>
        <div class="body">${this.renderBody()}</div>
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'delivery-card': DeliveryCard;
  }
}
