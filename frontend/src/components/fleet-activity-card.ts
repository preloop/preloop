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
import './pulse-histogram.ts';
import { histogramHasData, type HistogramSeries } from './pulse-histogram';
import { WORK_TOOLS } from './activity-feed';
import type { OverviewPulse, PulseDefinition } from '../overview-pulse-api';

/** Rows the preview shows on a wide screen and on a phone. */
export const FLEET_PREVIEW_ROWS = 6;
export const FLEET_PREVIEW_ROWS_NARROW = 3;
const NARROW = '(max-width: 768px)';

const FILTER_LABELS: Record<FeedFilter, string> = {
  all: 'All',
  errors: 'Errors',
  work: 'Work',
};

/**
 * What Fleet activity counts, when the server did not say (an older core).
 * The server's copy (`OverviewPulse.activity.definition`) wins: the link is
 * built from the same lists the histogram was counted with.
 */
export const FLEET_DEFINITION: PulseDefinition = {
  event_type: 'tool_call',
  error_statuses: ['failed', 'upstream_error', 'declined'],
  ran_statuses: ['executed'],
  work_tools: [...WORK_TOOLS],
};

/**
 * The Audit page on exactly the card's rows: the same event type, the same
 * window (to the instant, not the calendar day) and the same filter.
 *
 * - All: every `tool_call` row in the window.
 * - Errors: those whose outcome is one of the error statuses.
 * - Work: those that ran (`executed`) and called one of the work tools.
 */
export function fleetHistoryHref(
  filter: FeedFilter,
  window: { since: string; until: string } | null,
  definition: PulseDefinition = FLEET_DEFINITION
): string {
  const params = new URLSearchParams();
  params.append('event_type', definition.event_type);
  if (filter === 'errors') {
    for (const status of definition.error_statuses) {
      params.append('outcome', status);
    }
    params.set('outcome_match', 'any');
  } else if (filter === 'work') {
    for (const status of definition.ran_statuses) {
      params.append('outcome', status);
    }
    params.set('outcome_match', 'any');
    for (const tool of definition.work_tools) params.append('tool', tool);
  }
  if (window) {
    params.set('since', window.since);
    params.set('until', window.until);
  }
  return `/console/audit?${params}`;
}

/**
 * Fleet activity: how busy the fleet is and how much of it is failing.
 *
 * Fleet activity is the account's tool calls, the Audit page's `tool_call`
 * rows. One histogram over the page range, stacked from three disjoint
 * series that add up to every call: errors (failed or refused, red), work
 * (a work tool that ran, green) and the rest (blue). Model gateway calls are
 * the Usage card's figure and console sign-ins are people, so neither is
 * here. The All | Errors | Work filter applies to the chart, the rows and
 * the Audit link alike: Errors and Work draw only their own series, the rows
 * are the same calls, and the link opens Audit on exactly that set.
 */
@customElement('fleet-activity-card')
export class FleetActivityCard extends LitElement {
  @property({ type: Boolean }) refreshing = false;
  @property({ attribute: false }) pulse: OverviewPulse | null = null;
  @property({ type: Boolean }) failed = false;
  /** "this month": the page range, set on the Usage card. */
  @property({ type: String }) rangePhrase = '';
  @property({ attribute: false }) feedContext: FeedContext = {};
  @property({ type: Boolean }) usersFromHost = false;
  /** Forwarded to the feed: tool rows offer "Count this as work". */
  @property({ type: Boolean }) canDefineOutcomes = false;
  @property({ type: Boolean }) canManageTools = false;

  @state() private filter: FeedFilter = 'all';
  @state() private open = false;
  @state() private narrow = false;

  private media: MediaQueryList | null = null;
  private onMedia = () => {
    this.narrow = this.media?.matches ?? false;
  };

  static styles = [unsafeCSS(consoleStyles), overviewCardStyles];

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

  /** The series under the filter, bottom up: errors first, so a burst reads. */
  get series(): HistogramSeries[] {
    const pulse = this.pulse;
    if (!pulse) return [];
    const { activity, errors } = pulse.activity;
    const work = pulse.activity.work ?? activity.map(() => 0);
    const errorSeries: HistogramSeries = {
      name: 'Errors',
      values: errors,
      color: '--sl-color-danger-500',
    };
    const workSeries: HistogramSeries = {
      name: 'Work',
      values: work,
      color: '--sl-color-success-500',
    };
    if (this.filter === 'errors') return [errorSeries];
    if (this.filter === 'work') return [workSeries];
    return [
      errorSeries,
      workSeries,
      {
        name: 'Other calls',
        values: activity,
        color: '--sl-color-primary-500',
      },
    ];
  }

  /** Every call in the window: the three series add up to it. */
  private get totals(): { calls: number; errors: number; work: number } {
    const a = this.pulse?.activity;
    if (!a) return { calls: 0, errors: 0, work: 0 };
    const work = a.work_total ?? 0;
    return {
      calls: a.activity_total + a.errors_total + work,
      errors: a.errors_total,
      work,
    };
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
    const { calls, errors } = this.totals;
    if (calls === 0) {
      return html`<div class="empty-line" data-testid="fleet-quiet">
        No tool calls ${this.rangePhrase}.
      </div>`;
    }
    const format = (n: number) => n.toLocaleString();
    return html`<div class="figures" data-testid="fleet-figures">
      <span><strong>${format(calls)}</strong> tool calls</span>
      ${
        errors > 0
          ? html`<span class="sep">·</span>
              <span><strong>${format(errors)}</strong> failed or refused</span>`
          : nothing
      }
      <span class="sep">·</span>
      <span class="meta">${this.rangePhrase}</span>
    </div>`;
  }

  private renderChart() {
    const pulse = this.pulse;
    if (!pulse) {
      if (this.failed) return nothing;
      // The chart's final height: bars, axis and legend.
      return html`<sl-skeleton
        class="chart-skeleton"
        effect="none"
        style="width: 100%; height: var(--overview-chart-height);"
      ></sl-skeleton>`;
    }
    const series = this.series;
    if (!histogramHasData(series)) {
      // Nothing in the window under this filter: no empty frame.
      return this.totals.calls > 0
        ? html`<div class="empty-line chart-empty">
            ${
              this.filter === 'errors'
                ? `No failed or refused calls ${this.rangePhrase}.`
                : `No work tool calls ${this.rangePhrase}.`
            }
          </div>`
        : nothing;
    }
    return html`<pulse-histogram
      data-testid="fleet-histogram"
      .label=${`${series.map((s) => s.name).join(', ')} per ${
        pulse.granularity
      } ${this.rangePhrase}`}
      .series=${series}
      .starts=${pulse.buckets}
      .granularity=${pulse.granularity}
      ?legend=${true}
    ></pulse-histogram>`;
  }

  private get historyLabel(): string {
    if (this.filter === 'errors')
      return 'These failed or refused calls in Audit';
    if (this.filter === 'work') return 'These work tool calls in Audit';
    return 'These tool calls in Audit';
  }

  render() {
    const context = this.feedContext;
    const rows = this.narrow ? FLEET_PREVIEW_ROWS_NARROW : FLEET_PREVIEW_ROWS;
    return html`
      <sl-card class="content-card">
        <div slot="header" class="card-head">
          <div class="title">Fleet activity</div>
          ${
            this.refreshing
              ? html`<small role="status">Refreshing…</small>`
              : nothing
          }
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
              .auditWindow=${this.pulse ?? undefined}
              .preview=${rows}
              .filter=${this.filter}
              .parallelHistory=${true}
              ?onlyTools=${true}
              .flows=${context.flows ?? []}
              .agents=${context.agents ?? []}
              .executions=${context.executions ?? []}
              .budgetPolicies=${context.budgetPolicies ?? []}
              .users=${context.users ?? null}
              ?usersFromHost=${this.usersFromHost}
              ?canManageTools=${this.canManageTools}
              ?canDefineOutcomes=${this.canDefineOutcomes}
            ></activity-feed>
            <div class="footer">
              <a
                href=${fleetHistoryHref(
                  this.filter,
                  this.pulse
                    ? { since: this.pulse.since, until: this.pulse.until }
                    : null,
                  this.pulse?.activity.definition ?? FLEET_DEFINITION
                )}
                data-testid="fleet-history"
                >${this.historyLabel} →</a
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
