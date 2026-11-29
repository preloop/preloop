import { LitElement, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatRelativeTime } from './relative-time-label';
import { overviewCardStyles } from './overview-card-styles';
import {
  histogramIds,
  histogramStyles,
  renderHistogram,
} from './pulse-histogram';
import { sparklineStyles } from './sparkline';
import {
  outputActionLabel,
  outputKindLabel,
  type OutputKind,
  type OverviewPulse,
  type PulseOutput,
} from '../overview-pulse-api';

/** Drill-down rows shown before "Show all". */
export const DELIVERY_PREVIEW_ROWS = 5;

export const NO_OUTPUTS = 'No agent outputs recorded this period.';
export const NO_SOURCE = 'No delivery source connected';

const KINDS: { kind: OutputKind; key: keyof OverviewPulse['delivery'] }[] = [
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

  @state() private kind: OutputKind | null = null;
  @state() private expanded = false;
  @state() private open = false;

  private readonly ids = histogramIds('delivery');

  static styles = [
    unsafeCSS(consoleStyles),
    sparklineStyles,
    histogramStyles,
    overviewCardStyles,
  ];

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
    return html`<div class="figures" data-testid="delivery-counts">
      ${present.map(({ kind, key }, index) => {
        const count = Number(delivery[key]);
        return html`${index > 0 ? html`<span class="sep">·</span>` : nothing}
          <button
            type="button"
            class="link-button"
            aria-pressed=${this.kind === kind ? 'true' : 'false'}
            @click=${() => this.toggleKind(kind)}
          >
            ${count.toLocaleString()} ${outputKindLabel(kind, count)}
          </button>`;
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
      return html`<sl-skeleton
          effect="none"
          style="width: 45%; height: 2.2rem;"
        ></sl-skeleton>
        <sl-skeleton
          effect="none"
          style="width: 100%; height: 40px;"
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
      </div>
      ${renderHistogram(
        `Agent outputs per ${this.pulse?.granularity ?? 'day'} ${this.rangePhrase}`,
        [
          {
            name: 'Outputs',
            values: delivery.buckets,
            color: '--sl-color-primary-500',
            opacity: 0.85,
          },
        ],
        this.ids
      )}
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
