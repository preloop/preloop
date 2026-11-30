import { LitElement, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/radio-button/radio-button.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import consoleStyles from '../styles/console-styles.css?inline';
import './activity-feed.ts';
import type { FeedContext, FeedFilter } from './activity-feed';
import { overviewCardStyles } from './overview-card-styles';
import {
  histogramIds,
  histogramStyles,
  renderHistogram,
  renderHistogramLegend,
  type HistogramSeries,
} from './pulse-histogram';
import { sparklineStyles } from './sparkline';
import { exceptionsAuditHref } from '../utils/audit-exceptions';
import type { OverviewPulse } from '../overview-pulse-api';

/** Rows the preview shows on a wide screen and on a phone. */
export const FLEET_PREVIEW_ROWS = 6;
export const FLEET_PREVIEW_ROWS_NARROW = 3;
const NARROW = '(max-width: 768px)';

const FILTER_LABELS: Record<FeedFilter, string> = {
  all: 'All',
  errors: 'Errors',
  work: 'Work',
};

/** A calendar day in the reader's zone, the Audit page's date filter. */
function auditDay(startDate: string | null): string | null {
  const start = startDate ? new Date(startDate) : null;
  if (!start || Number.isNaN(start.getTime())) return null;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${start.getFullYear()}-${pad(start.getMonth() + 1)}-${pad(start.getDate())}`;
}

/** The Audit page on the same filter and window as the card. */
export function fleetHistoryHref(
  filter: FeedFilter,
  startDate: string | null
): string {
  if (filter === 'errors') return exceptionsAuditHref(startDate);
  const params = new URLSearchParams();
  if (filter === 'work') params.set('event_type', 'tool_call');
  const day = auditDay(startDate);
  if (day) params.set('start_date', day);
  const query = params.toString();
  return `/console/audit${query ? `?${query}` : ''}`;
}

/**
 * Fleet activity: how busy the fleet is and how much of it is failing.
 *
 * One stacked histogram over the page range (ordinary activity, work
 * delivered, errors and denials; console sign-ins are not fleet activity),
 * the totals in text above it, an All | Errors | Work filter that applies to
 * both the chart and the rows, then a bounded preview of the live feed and
 * a link to the same filter on the Audit page.
 *
 * The work series is the Delivery card's own count per bucket; the card does
 * not print its total, because Delivery does.
 */
@customElement('fleet-activity-card')
export class FleetActivityCard extends LitElement {
  @property({ attribute: false }) pulse: OverviewPulse | null = null;
  @property({ type: Boolean }) loading = false;
  @property({ type: Boolean }) failed = false;
  /** "this month": the page range, set on the Usage card. */
  @property({ type: String }) rangePhrase = '';
  @property({ type: String }) startDate: string | null = null;
  @property({ attribute: false }) feedContext: FeedContext = {};
  @property({ type: Boolean }) usersFromHost = false;
  /** Forwarded to the feed: tool rows offer "Count this as work". */
  @property({ type: Boolean }) canDefineOutcomes = false;

  @state() private filter: FeedFilter = 'all';
  @state() private open = false;
  @state() private narrow = false;

  private readonly ids = histogramIds('fleet');
  private media: MediaQueryList | null = null;
  private onMedia = () => {
    this.narrow = this.media?.matches ?? false;
  };

  static styles = [
    unsafeCSS(consoleStyles),
    sparklineStyles,
    histogramStyles,
    overviewCardStyles,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (typeof window.matchMedia === 'function') {
      this.media = window.matchMedia(NARROW);
      this.narrow = this.media.matches;
      this.media.addEventListener?.('change', this.onMedia);
    }
  }

  disconnectedCallback(): void {
    this.media?.removeEventListener?.('change', this.onMedia);
    super.disconnectedCallback();
  }

  /** The three series, bottom up: errors first so a burst reads at once. */
  get series(): HistogramSeries[] {
    const pulse = this.pulse;
    if (!pulse) return [];
    const work = pulse.delivery.buckets;
    const errors = pulse.activity.errors;
    // In All the stack adds up to the "N agent actions" figure: errors plus
    // successful actions, with the actions that delivered an output drawn
    // as work. Only outputs a tool call produced are actions; flow-run PRs
    // and session files are not, so they appear under Work alone.
    const callWork = pulse.activity.activity.map((value, i) =>
      Math.min(value, pulse.delivery.call_buckets?.[i] ?? 0)
    );
    const activity = pulse.activity.activity.map(
      (value, i) => value - callWork[i]
    );
    const all: Record<FeedFilter, HistogramSeries[]> = {
      all: [
        {
          name: 'Errors and denials',
          values: errors,
          color: '--sl-color-danger-500',
        },
        {
          name: 'Work delivered',
          values: callWork,
          color: '--sl-color-success-500',
        },
        {
          name: 'Activity',
          values: activity,
          color: '--sl-color-primary-500',
          opacity: 0.45,
        },
      ],
      errors: [
        {
          name: 'Errors and denials',
          values: errors,
          color: '--sl-color-danger-500',
        },
      ],
      work: [
        {
          name: 'Work delivered',
          values: work,
          color: '--sl-color-success-500',
        },
      ],
    };
    return all[this.filter];
  }

  private setFilter(event: Event): void {
    const value = (event.target as HTMLInputElement).value as FeedFilter;
    if (value in FILTER_LABELS) this.filter = value;
  }

  private renderFigures() {
    const pulse = this.pulse;
    if (this.failed && !pulse) {
      return html`<div class="empty-line" data-testid="fleet-unavailable">
        Unavailable
      </div>`;
    }
    if (!pulse) {
      return html`<sl-skeleton
        effect="none"
        style="width: 60%; height: 1rem;"
      ></sl-skeleton>`;
    }
    const { activity_total: actions, errors_total: errors } = pulse.activity;
    const total = actions + errors;
    if (total === 0) {
      return html`<div class="empty-line" data-testid="fleet-quiet">
        No agent activity ${this.rangePhrase}.
      </div>`;
    }
    const format = (n: number) => n.toLocaleString();
    return html`<div class="figures" data-testid="fleet-figures">
      <span><strong>${format(total)}</strong> agent actions</span>
      ${
        errors > 0
          ? html`<span class="sep">·</span>
              <span><strong>${format(errors)}</strong> failed or denied</span>`
          : nothing
      }
      <span class="sep">·</span>
      <span class="meta">${this.rangePhrase}</span>
    </div>`;
  }

  private renderChart() {
    if (this.loading && !this.pulse) {
      return html`<sl-skeleton
        effect="none"
        style="width: 100%; height: 40px;"
      ></sl-skeleton>`;
    }
    const series = this.series;
    const chart = renderHistogram(
      `${series.map((s) => s.name).join(', ')} per ${
        this.pulse?.granularity ?? 'day'
      } ${this.rangePhrase}`,
      series,
      this.ids
    );
    if (chart === nothing) {
      // Nothing in the window under this filter: no empty frame.
      return this.pulse &&
        this.pulse.activity.activity_total + this.pulse.activity.errors_total >
          0
        ? html`<div class="empty-line">
            ${
              this.filter === 'errors'
                ? `No errors or denials ${this.rangePhrase}.`
                : `No work delivered ${this.rangePhrase}.`
            }
          </div>`
        : nothing;
    }
    return html`${chart}${renderHistogramLegend(series)}`;
  }

  render() {
    const context = this.feedContext;
    const rows = this.narrow ? FLEET_PREVIEW_ROWS_NARROW : FLEET_PREVIEW_ROWS;
    return html`
      <sl-card class="content-card">
        <div slot="header" class="card-head">
          <div class="title">Fleet activity</div>
          <sl-radio-group
            size="small"
            label="Show"
            value=${this.filter}
            @sl-change=${this.setFilter}
          >
            ${(Object.keys(FILTER_LABELS) as FeedFilter[]).map(
              (key) =>
                html`<sl-radio-button value=${key}
                  >${FILTER_LABELS[key]}</sl-radio-button
                >`
            )}
          </sl-radio-group>
        </div>
        <div class="body">
          ${this.renderFigures()} ${this.renderChart()}
          <button
            type="button"
            class="link-button detail-toggle"
            aria-expanded=${this.open ? 'true' : 'false'}
            aria-controls="fleet-detail"
            @click=${() => (this.open = !this.open)}
          >
            ${this.open ? 'Hide recent events' : 'Show recent events'}
          </button>
          <div id="fleet-detail" class="detail ${this.open ? 'open' : ''}">
            <activity-feed
              .preview=${rows}
              .filter=${this.filter}
              .parallelHistory=${true}
              .flows=${context.flows ?? []}
              .agents=${context.agents ?? []}
              .executions=${context.executions ?? []}
              .budgetPolicies=${context.budgetPolicies ?? []}
              .users=${context.users ?? null}
              ?usersFromHost=${this.usersFromHost}
              ?canDefineOutcomes=${this.canDefineOutcomes}
            ></activity-feed>
            <div class="footer">
              <a
                href=${fleetHistoryHref(this.filter, this.startDate)}
                data-testid="fleet-history"
                >${
                  this.filter === 'errors'
                    ? 'All failures and denials in Audit'
                    : this.filter === 'work'
                      ? 'All tool calls in Audit'
                      : 'Full history in Audit'
                }
                →</a
              >
            </div>
          </div>
        </div>
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'fleet-activity-card': FleetActivityCard;
  }
}
