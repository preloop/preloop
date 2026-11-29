import { REST_API_PREFIX } from '../api-path';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';

import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/radio-button/radio-button.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';

import { fetchWithAuth } from '../api';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  DEFAULT_PULSE_WINDOW,
  PULSE_WINDOWS,
  PULSE_WINDOW_PHRASE,
  PULSE_WINDOW_STORAGE_KEY,
  type PlacedMarker,
  type PulseBucket,
  type PulseResponse,
  type PulseWindow,
  axisTicks,
  bucketLabel,
  isPulseWindow,
  markerHref,
  markerText,
  parseUtc,
  placeMarkers,
  pulseSliceHref,
} from '../utils/audit-pulse';

/** How often the band asks again while it is on screen. */
const REFRESH_MS = 60_000;

/**
 * The Overview pulse band: what the account did and what failed or was
 * denied, as two histograms on one time axis, with a mark where a new agent,
 * device, flow or error type first appears. One request per window
 * (`GET /audit-logs/pulse`), counted on the server.
 *
 * Every bar with a count is a link to the Audit page narrowed to that
 * bucket; a failures bar also carries the failure outcomes.
 */
@customElement('pulse-band')
export class PulseBand extends LitElement {
  @state() private window: PulseWindow = DEFAULT_PULSE_WINDOW;
  @state() private data: PulseResponse | null = null;
  @state() private loading = true;
  @state() private failed = false;
  @state() private chartWidth = 0;

  private request = 0;
  private timer: number | null = null;
  private resizeObserver: ResizeObserver | null = null;
  private observed: HTMLElement | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    try {
      const stored = localStorage.getItem(PULSE_WINDOW_STORAGE_KEY);
      if (isPulseWindow(stored)) this.window = stored;
    } catch {
      // Storage may be blocked; the default window still works.
    }
    void this.load();
    this.timer = window.setInterval(() => void this.load(), REFRESH_MS);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this.timer !== null) window.clearInterval(this.timer);
    this.timer = null;
    this.resizeObserver?.disconnect();
    this.resizeObserver = null;
    this.observed = null;
  }

  protected updated(): void {
    // The chart is re-created when the body switches state (skeleton,
    // quiet, bars), so follow whichever element is on screen now.
    const chart = this.renderRoot.querySelector<HTMLElement>('.chart');
    if (!chart || chart === this.observed) return;
    this.resizeObserver ??= new ResizeObserver((entries) => {
      const width = Math.round(entries[0]?.contentRect.width ?? 0);
      if (width && width !== this.chartWidth) this.chartWidth = width;
    });
    if (this.observed) this.resizeObserver.unobserve(this.observed);
    this.observed = chart;
    this.resizeObserver.observe(chart);
  }

  /** Fetch the current window. A slower answer for an old window is dropped. */
  async load(): Promise<void> {
    const request = ++this.request;
    const window = this.window;
    if (!this.data || this.data.window !== window) this.loading = true;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/audit-logs/pulse?window=${window}`
      );
      if (request !== this.request) return;
      // A viewer without the audit permission has no pulse to see, and a
      // card saying so would be noise on their Overview.
      if (response.status === 403) {
        this.hidden = true;
        return;
      }
      if (!response.ok) throw new Error(`pulse ${response.status}`);
      this.hidden = false;
      const data = (await response.json()) as PulseResponse;
      if (request !== this.request) return;
      this.data = data;
      this.failed = false;
    } catch {
      if (request !== this.request) return;
      // Keep bars already on screen; say so only when there are none.
      this.failed = !this.data || this.data.window !== window;
    } finally {
      if (request === this.request) this.loading = false;
    }
  }

  private setWindow(value: string): void {
    if (!isPulseWindow(value) || value === this.window) return;
    this.window = value;
    try {
      localStorage.setItem(PULSE_WINDOW_STORAGE_KEY, value);
    } catch {
      // Non-fatal: the window applies for this visit.
    }
    void this.load();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }

      :host([hidden]) {
        display: none;
      }

      .content-card {
        width: 100%;
      }

      .head {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        justify-content: space-between;
      }

      .title-line {
        align-items: baseline;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        min-width: 0;
      }

      .title {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }

      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }

      .window-switch sl-radio-group::part(form-control-label) {
        clip: rect(0 0 0 0);
        height: 1px;
        overflow: hidden;
        position: absolute;
        white-space: nowrap;
        width: 1px;
      }

      /* Series names sit in a narrow gutter left of the bars, so the two
         histograms and the axis below share one horizontal scale. */
      .grid {
        display: grid;
        grid-template-columns: 7.5rem minmax(0, 1fr);
        column-gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }

      .series-label {
        align-self: end;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        line-height: 1.3;
        padding-bottom: 2px;
      }

      .series-label strong {
        color: var(--sl-color-neutral-900);
        display: block;
        font-variant-numeric: tabular-nums;
        font-weight: 600;
      }

      .chart {
        min-width: 0;
        position: relative;
      }

      .markers {
        height: 0;
        position: relative;
      }

      .markers.lanes-1 {
        height: 22px;
      }

      .markers.lanes-2 {
        height: 44px;
      }

      .marker {
        align-items: center;
        color: var(--console-link-color);
        display: inline-flex;
        font-size: 12px;
        gap: 4px;
        line-height: 18px;
        max-width: 168px;
        position: absolute;
        text-decoration: none;
        white-space: nowrap;
      }

      .marker.end {
        flex-direction: row-reverse;
        transform: translateX(-100%);
      }

      .marker:hover .marker-text,
      .marker:focus-visible .marker-text {
        text-decoration: underline;
      }

      .marker-text {
        overflow: hidden;
        text-overflow: ellipsis;
      }

      .marker-dot {
        background: var(--console-link-color);
        border-radius: 50%;
        flex: none;
        height: 7px;
        width: 7px;
      }

      .marker-more {
        color: var(--console-meta-color);
        flex: none;
      }

      /* The tick runs from the label down through the activity bars, so the
         eye lands on the bucket the source appeared in. */
      .marker-tick {
        border-left: 1px dashed
          color-mix(in srgb, var(--console-link-color) 70%, transparent);
        pointer-events: none;
        position: absolute;
        top: 0;
        bottom: 0;
      }

      .bars {
        align-items: end;
        border-bottom: 1px solid var(--console-hairline);
        display: grid;
        gap: 2px;
        grid-template-columns: repeat(var(--n), minmax(0, 1fr));
        position: relative;
      }

      .bars.events {
        height: 72px;
      }

      .bars.failures {
        height: 40px;
        margin-top: var(--sl-spacing-x-small);
      }

      .slot {
        align-items: end;
        display: flex;
        height: 100%;
        min-width: 0;
      }

      .bar-link {
        align-items: end;
        border-radius: 2px 2px 0 0;
        display: flex;
        height: 100%;
        width: 100%;
      }

      .bar-link:hover,
      .bar-link:focus-visible {
        background: var(--console-hover-tint);
        outline: none;
      }

      .bar-link:focus-visible {
        box-shadow: 0 0 0 2px var(--sl-color-primary-600);
      }

      .fill {
        border-radius: 2px 2px 0 0;
        height: var(--h);
        min-height: 2px;
        width: 100%;
      }

      .events .fill {
        background: color-mix(
          in srgb,
          var(--sl-color-neutral-600) 70%,
          transparent
        );
      }

      .bar-link:hover .fill,
      .bar-link:focus-visible .fill {
        background: var(--sl-color-primary-600);
      }

      .failures .fill {
        background: var(--sl-color-danger-600);
      }

      .failures .bar-link:hover .fill,
      .failures .bar-link:focus-visible .fill {
        background: var(--sl-color-danger-700);
      }

      .axis {
        color: var(--console-meta-color);
        font-size: 12px;
        height: 18px;
        margin-top: 4px;
        position: relative;
      }

      .axis span {
        position: absolute;
        transform: translateX(-50%);
        white-space: nowrap;
      }

      .axis span:first-child {
        transform: none;
      }

      .axis span:last-child {
        transform: translateX(-100%);
      }

      .quiet,
      .problem {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin-top: var(--sl-spacing-small);
      }

      .skeleton {
        height: 140px;
        margin-top: var(--sl-spacing-medium);
      }

      /* On a phone the gutter moves above the bars and the 1d/7d windows
         keep every bucket; the bars just get thinner. */
      @media (max-width: 640px) {
        .grid {
          grid-template-columns: minmax(0, 1fr);
        }
        .series-label {
          display: flex;
          gap: var(--sl-spacing-x-small);
          padding: var(--sl-spacing-x-small) 0 2px;
        }
        .series-label strong {
          display: inline;
        }
        .gutter {
          display: none;
        }
        .bars {
          gap: 1px;
        }
        /* Three ticks fit a phone; five overlap. */
        .axis span:nth-child(2),
        .axis span:nth-child(4) {
          display: none;
        }
      }
    `,
  ];

  private renderBars(
    data: PulseResponse,
    series: 'events' | 'failures',
    max: number
  ) {
    const noun = series === 'events' ? 'events' : 'failed or denied';
    return html`
      <div
        class="bars ${series}"
        style="--n: ${data.buckets.length}"
        role="list"
        aria-label=${series === 'events' ? 'Activity' : 'Failures and denials'}
      >
        ${data.buckets.map((bucket: PulseBucket) => {
          const count = bucket[series];
          if (count === 0) {
            return html`<span class="slot" role="listitem"></span>`;
          }
          const label = `${bucketLabel(bucket, data.bucket_seconds)}: ${count} ${noun}`;
          // The list item wraps the link, so the bar keeps its link role.
          return html`<span class="slot" role="listitem"
            ><a
              class="bar-link"
              href=${pulseSliceHref(bucket, data.bucket_seconds, series)}
              title=${label}
              aria-label=${label}
              ><span
                class="fill"
                style="--h: ${Math.max(4, Math.round((count / max) * 100))}%"
              ></span></a
          ></span>`;
        })}
      </div>
    `;
  }

  private renderMarkers(data: PulseResponse, placed: PlacedMarker[]) {
    if (placed.length === 0) return nothing;
    const lanes = Math.max(...placed.map((p) => p.lane)) + 1;
    return html`
      <div class="markers lanes-${lanes}" aria-label="New sources">
        ${repeat(
          placed,
          (p) => `${p.marker.kind}:${p.marker.key}`,
          (p) => {
            const all = [p.marker, ...p.more];
            const title = all
              .map(
                (m) =>
                  `${markerText(m)} (first seen ${parseUtc(
                    m.first_seen
                  ).toLocaleString()})`
              )
              .join('\n');
            return html`<a
              class="marker ${p.alignEnd ? 'end' : ''}"
              style="left: ${p.left}%; top: ${p.lane * 22}px"
              href=${markerHref(p.marker, data)}
              title=${title}
              ><span class="marker-dot"></span
              ><span class="marker-text">${markerText(p.marker)}</span>${
                p.more.length
                  ? html`<span class="marker-more">+${p.more.length}</span>`
                  : nothing
              }</a
            >`;
          }
        )}
      </div>
    `;
  }

  private renderTicks(placed: PlacedMarker[]) {
    return placed.map(
      (p) => html`<span class="marker-tick" style="left: ${p.left}%"></span>`
    );
  }

  private renderChart(data: PulseResponse) {
    const maxEvents = Math.max(1, ...data.buckets.map((b) => b.events));
    const maxFailures = Math.max(1, ...data.buckets.map((b) => b.failures));
    const placed = placeMarkers(
      data.markers,
      data.buckets.length,
      this.chartWidth || 800
    );
    const ticks = axisTicks(data);
    return html`
      <div class="grid">
        <span class="gutter"></span>
        <div class="chart">${this.renderMarkers(data, placed)}</div>

        <div class="series-label">
          Activity <strong>${data.events_total.toLocaleString()}</strong>
        </div>
        <div class="chart">
          ${this.renderBars(data, 'events', maxEvents)}
          ${this.renderTicks(placed)}
        </div>

        <div class="series-label">
          Failures and denials
          <strong>${data.failures_total.toLocaleString()}</strong>
        </div>
        <div class="chart">
          ${this.renderBars(data, 'failures', maxFailures)}
        </div>

        <span class="gutter"></span>
        <div class="axis" aria-hidden="true">
          ${ticks.map(
            (tick) =>
              html`<span style="left: ${tick.left}%">${tick.label}</span>`
          )}
        </div>
      </div>
    `;
  }

  private renderBody() {
    const data = this.data;
    if (this.failed) {
      return html`<div class="problem" role="status">
        The pulse could not be loaded. It will try again in a minute.
      </div>`;
    }
    if (this.loading && (!data || data.window !== this.window)) {
      return html`<sl-skeleton class="skeleton" effect="sheen"></sl-skeleton>`;
    }
    if (!data) return nothing;
    if (data.events_total === 0 && data.failures_total === 0) {
      return html`<div class="quiet">
        Quiet: no events in ${PULSE_WINDOW_PHRASE[data.window]}.
      </div>`;
    }
    return this.renderChart(data);
  }

  render() {
    const data = this.data;
    const summary =
      data && data.window === this.window && !this.failed
        ? `${PULSE_WINDOW_PHRASE[data.window]}, by ${
            data.bucket_seconds >= 3600
              ? `${data.bucket_seconds / 3600}h`
              : data.bucket_seconds >= 60
                ? `${data.bucket_seconds / 60}m`
                : `${data.bucket_seconds}s`
          }`
        : '';
    return html`
      <sl-card class="content-card pulse-card">
        <div class="head">
          <div class="title-line">
            <span class="title">Pulse</span>
            ${summary ? html`<span class="meta">${summary}</span>` : nothing}
          </div>
          <div class="window-switch">
            <sl-radio-group
              size="small"
              label="Pulse window"
              value=${this.window}
              @sl-change=${(event: Event) =>
                this.setWindow((event.target as HTMLInputElement).value)}
            >
              ${PULSE_WINDOWS.map(
                (value) =>
                  html`<sl-radio-button value=${value}
                    >${value}</sl-radio-button
                  >`
              )}
            </sl-radio-group>
          </div>
        </div>
        ${this.renderBody()}
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'pulse-band': PulseBand;
  }
}
