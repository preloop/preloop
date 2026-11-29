/**
 * Pulse: Activity and Failures/denials on one time axis.
 *
 * The page owns the window and the selected bucket, so Pulse and Work
 * delivered move together. A marker dot above a bar means something was seen
 * for the first time in that bucket: an error type, an agent, a device or a
 * flow.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  BAND_WINDOWS,
  MARKER_LABELS,
  bucketLabel,
  bucketRange,
  getPulse,
  BandReadError,
  type BandWindow,
  type PulseResponse,
} from '../overview-bands-api';
import { histogramStyles, renderHistogram } from './band-histogram';

export const FAILURES_HREF =
  '/console/audit?outcome=failed&outcome=deny&outcome_match=any';

/** Window picker shared by the bands. */
export function renderWindowPicker(
  current: BandWindow,
  onChange: (window: BandWindow) => void
) {
  return html`<div class="window-picker" role="radiogroup" aria-label="Window">
    ${BAND_WINDOWS.map(
      (w) =>
        html`<button
          type="button"
          role="radio"
          aria-checked=${w.value === current ? 'true' : 'false'}
          class=${w.value === current ? 'active' : ''}
          @click=${() => onChange(w.value)}
        >
          ${w.label}
        </button>`
    )}
  </div>`;
}

export const windowPickerStyles = css`
  .window-picker {
    display: inline-flex;
    border: 1px solid var(--sl-color-neutral-200);
    border-radius: var(--sl-border-radius-medium);
    overflow: hidden;
  }
  .window-picker button {
    border: 0;
    background: transparent;
    padding: 2px 10px;
    font: inherit;
    font-size: var(--console-text-meta);
    color: var(--sl-color-neutral-600);
    cursor: pointer;
  }
  .window-picker button + button {
    border-left: 1px solid var(--sl-color-neutral-200);
  }
  .window-picker button.active {
    background: var(--sl-color-primary-50);
    color: var(--sl-color-primary-700);
    font-weight: 600;
  }
  .window-picker button:focus-visible {
    outline: 2px solid var(--sl-color-primary-500);
    outline-offset: -2px;
  }
`;

@customElement('overview-pulse')
export class OverviewPulse extends LitElement {
  @property({ type: String }) window: BandWindow = '1d';
  @property({ type: Number }) selected: number | null = null;
  /** Test seam: skip the fetch and render this. */
  @property({ attribute: false }) data: PulseResponse | null = null;

  @state() private error: string | null = null;
  /** The reader lacks the permission behind this band: render nothing. */
  @state() private forbidden = false;
  @state() private loading = false;
  private fetched: BandWindow | null = null;
  private controller: AbortController | null = null;

  static styles = [
    unsafeCSS(consoleStyles),
    histogramStyles,
    windowPickerStyles,
    css`
      :host {
        display: block;
      }
      .card-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }
      .series {
        display: grid;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-small);
      }
      .series-head {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-600);
      }
      .series-head strong {
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body);
        font-variant-numeric: tabular-nums;
      }
      .swatch {
        display: inline-block;
        width: 8px;
        height: 8px;
        border-radius: 2px;
        margin-right: 6px;
      }
      .detail {
        margin-top: var(--sl-spacing-small);
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-700);
      }
      .markers {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        margin-top: var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
      }
      .marker-chip {
        display: inline-flex;
        align-items: center;
        gap: 4px;
      }
      .marker-chip::before {
        content: '';
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-warning-500);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
    `,
  ];

  protected updated(): void {
    if (this.data && this.fetched === null) return;
    if (this.fetched !== this.window) void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.controller?.abort();
  }

  /** Re-read the current window (the page's live refresh calls this). */
  async load(): Promise<void> {
    this.fetched = this.window;
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    this.loading = true;
    try {
      const data = await getPulse(this.window, controller.signal);
      if (!Array.isArray(data?.buckets)) throw new BandReadError(500);
      this.data = data;
      this.error = null;
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof BandReadError && error.status === 403) {
        this.forbidden = true;
        return;
      }
      this.error =
        error instanceof Error ? error.message : 'Pulse could not be loaded.';
    } finally {
      if (this.controller === controller) this.loading = false;
    }
  }

  private emit(name: string, detail: unknown): void {
    this.dispatchEvent(
      new CustomEvent(name, { detail, bubbles: true, composed: true })
    );
  }

  render() {
    if (this.forbidden) return nothing;
    const data = this.data?.window === this.window ? this.data : null;
    return html`<sl-card class="content-card" data-testid="overview-pulse">
      <div class="card-header">
        <div class="card-title">Pulse</div>
        ${renderWindowPicker(this.window, (w) =>
          this.emit('band-window-change', w)
        )}
      </div>
      ${
        this.error
          ? html`<p class="meta" role="alert">${this.error}</p>`
          : data
            ? this.renderBody(data)
            : html`<sl-skeleton style="height: 140px"></sl-skeleton>`
      }
    </sl-card>`;
  }

  private renderBody(data: PulseResponse) {
    const ticks = data.buckets.map((b) =>
      bucketLabel(b.start, data.bucket_seconds)
    );
    const markers = new Map<number, string[]>();
    for (const m of data.markers)
      markers.set(m.bucket, [
        ...(markers.get(m.bucket) ?? []),
        `${MARKER_LABELS[m.dimension]}: ${m.label}`,
      ]);
    const activity = data.buckets.map((b) => b.activity);
    const failures = data.buckets.map((b) => b.failures);
    const sum = (v: number[]) => v.reduce((a, b) => a + b, 0);
    const select = (index: number | null) =>
      this.emit('band-bucket-select', index);
    const sel = this.selected;
    const selBucket = sel !== null ? data.buckets[sel] : undefined;
    const selMarkers =
      sel !== null
        ? data.markers.filter((m) => m.bucket === sel)
        : data.markers;
    return html`
      <div class="series">
        <div class="series-head">
          <span
            ><span
              class="swatch"
              style="background: var(--sl-color-primary-500)"
            ></span
            >Activity</span
          >
          <strong>${sum(activity).toLocaleString()}</strong>
        </div>
        ${renderHistogram({
          label: 'Activity per bucket',
          series: [
            {
              key: 'activity',
              label: 'Events',
              color: 'var(--sl-color-primary-500)',
              values: activity,
            },
          ],
          ticks,
          selected: sel,
          onSelect: select,
          markers,
          height: 56,
        })}
        <div class="series-head">
          <span
            ><span
              class="swatch"
              style="background: var(--sl-color-danger-600)"
            ></span
            ><a href=${FAILURES_HREF}>Failures and denials</a></span
          >
          <strong>${sum(failures).toLocaleString()}</strong>
        </div>
        ${renderHistogram({
          label: 'Failures and denials per bucket',
          series: [
            {
              key: 'failures',
              label: 'Failures',
              color: 'var(--sl-color-danger-600)',
              values: failures,
            },
          ],
          ticks,
          selected: sel,
          onSelect: select,
          height: 40,
        })}
      </div>
      ${
        selBucket
          ? html`<div class="detail" data-testid="pulse-selection">
              <span>${bucketRange(selBucket.start, data.bucket_seconds)}</span>
              <span>${selBucket.activity} events</span>
              <span>${selBucket.failures} failed or denied</span>
              <a
                href="#"
                @click=${(e: Event) => {
                  e.preventDefault();
                  select(null);
                }}
                >Clear</a
              >
            </div>`
          : nothing
      }
      ${
        selMarkers.length
          ? html`<div class="markers" data-testid="pulse-markers">
              ${selMarkers
                .slice(0, 8)
                .map(
                  (m) =>
                    html`<span class="marker-chip"
                      >${MARKER_LABELS[m.dimension]}:
                      ${
                        m.href
                          ? html`<a href=${m.href}>${m.label}</a>`
                          : m.label
                      }</span
                    >`
                )}
            </div>`
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'overview-pulse': OverviewPulse;
  }
}
