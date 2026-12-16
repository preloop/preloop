import { LitElement, css, html, nothing, svg } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  SPARKLINE_HEIGHT,
  SPARKLINE_WIDTH,
  renderSparklineSvg,
  sparklineIds,
  sparklineStyles,
} from './sparkline';
import {
  bucketPosition,
  bucketRangeLabel,
  chartAxisStyles,
  renderTimeAxis,
  type AxisGranularity,
} from './chart-axis';

/**
 * The Overview's count histograms (Fleet activity, Delivery).
 *
 * They are drawn in the Usage chart's own frame so the three read as one
 * system: the same 100x40 viewBox stretched to the card width at 40px, the
 * same time axis under it (see `chart-axis.ts`), the same one-time reveal,
 * an `aria-label` that says what the bars are, and the legend underneath in
 * the Usage legend's type. Usage's primary blue is ordinary activity; the
 * only other colours are success for delivered work and danger for errors,
 * because those are the two states the console colours anywhere else.
 *
 * Pointing at a bar (or focusing the chart and using the arrow keys) opens
 * a tooltip with the bucket's time range and the count of every series in
 * it, so a spike can be dated and read without leaving the card.
 */
export interface HistogramSeries {
  /** Legend and tooltip text; the total is printed by the card, not here. */
  name: string;
  values: (number | null)[];
  /** A Shoelace colour token, e.g. `--sl-color-primary-500`. */
  color: string;
}

/** Height of the tallest bar, as a share of the frame. */
const HEADROOM = 4;
/** Space between bars, in viewBox units of a 100-wide frame. */
const GAP_RATIO = 0.25;

/** The total of every series in bucket `i`. */
function stackAt(series: HistogramSeries[], i: number): number {
  return series.reduce((sum, s) => sum + Math.max(0, s.values[i] || 0), 0);
}

/** True when there is at least one bar to draw. */
export function histogramHasData(series: HistogramSeries[]): boolean {
  const count = Math.max(0, ...series.map((s) => s.values.length));
  for (let i = 0; i < count; i += 1) if (stackAt(series, i) > 0) return true;
  return false;
}

let instances = 0;

@customElement('pulse-histogram')
export class PulseHistogram extends LitElement {
  /** What the bars are, for screen readers ("Tool calls per day ..."). */
  @property({ type: String }) label = '';
  /** Stacked bottom up in this order; every series as long as `starts`. */
  @property({ attribute: false }) series: HistogramSeries[] = [];
  /** Bucket starts (ISO, UTC), one per bar. */
  @property({ attribute: false }) starts: string[] = [];
  @property({ type: String }) granularity: AxisGranularity = 'day';
  /** Show the legend with a single series too. */
  @property({ type: Boolean }) legend = false;

  /** The bucket the tooltip is open on. */
  @state() private active: number | null = null;

  private readonly ids = sparklineIds(`histogram-${(instances += 1)}`);

  static styles = [
    sparklineStyles,
    chartAxisStyles,
    css`
      :host {
        display: block;
        min-width: 0;
      }

      .frame {
        outline: none;
        position: relative;
      }

      .frame:focus-visible {
        border-radius: 2px;
        box-shadow: 0 0 0 2px var(--sl-color-primary-300);
      }

      .histogram-marker {
        fill: var(--sl-color-neutral-500);
        opacity: 0.14;
      }

      .tooltip {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
        border-radius: var(--sl-border-radius-medium);
        box-shadow: var(--sl-shadow-medium);
        color: var(--sl-color-neutral-900);
        font-size: 0.75rem;
        font-variant-numeric: tabular-nums;
        line-height: 1.4;
        max-width: 240px;
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
        pointer-events: none;
        position: absolute;
        bottom: calc(100% + 4px);
        white-space: nowrap;
        z-index: 2;
      }

      .tooltip-title {
        font-weight: 600;
        margin-bottom: 2px;
      }

      .tooltip-row {
        align-items: center;
        display: flex;
        gap: var(--sl-spacing-2x-small);
        justify-content: space-between;
      }

      .tooltip-row .name {
        align-items: center;
        color: var(--console-meta-color);
        display: inline-flex;
        gap: var(--sl-spacing-2x-small);
      }

      .histogram-swatch {
        border-radius: 2px;
        display: inline-block;
        flex: none;
        height: 8px;
        width: 8px;
      }
    `,
  ];

  private get count(): number {
    return Math.max(
      this.starts.length,
      ...this.series.map((s) => s.values.length)
    );
  }

  private bucketFromPointer(event: PointerEvent): number | null {
    const frame = event.currentTarget as HTMLElement;
    const rect = frame.getBoundingClientRect();
    if (rect.width <= 0 || this.count === 0) return null;
    const share = (event.clientX - rect.left) / rect.width;
    const index = Math.floor(share * this.count);
    return Math.min(this.count - 1, Math.max(0, index));
  }

  private onPointerMove = (event: PointerEvent): void => {
    this.active = this.bucketFromPointer(event);
  };

  private onPointerLeave = (): void => {
    this.active = null;
  };

  private onKeyDown = (event: KeyboardEvent): void => {
    const count = this.count;
    if (count === 0) return;
    const at = this.active ?? -1;
    if (event.key === 'ArrowRight') this.active = Math.min(count - 1, at + 1);
    else if (event.key === 'ArrowLeft')
      this.active = Math.max(0, at < 0 ? count - 1 : at - 1);
    else if (event.key === 'Home') this.active = 0;
    else if (event.key === 'End') this.active = count - 1;
    else if (event.key === 'Escape') this.active = null;
    else return;
    event.preventDefault();
  };

  private renderBars() {
    const count = this.count;
    const max = Math.max(
      0,
      ...Array.from({ length: count }, (_, i) => stackAt(this.series, i))
    );
    if (max <= 0) return nothing;
    const slot = SPARKLINE_WIDTH / count;
    const width = Math.max(slot * (1 - GAP_RATIO), 0.2);
    const scale = (SPARKLINE_HEIGHT - HEADROOM) / max;
    const bars: unknown[] = [];
    if (this.active != null) {
      bars.push(
        svg`<rect
          class="histogram-marker"
          x=${(this.active * slot).toFixed(2)}
          y="0"
          width=${slot.toFixed(2)}
          height=${SPARKLINE_HEIGHT}
        ></rect>`
      );
    }
    for (let i = 0; i < count; i += 1) {
      let base = SPARKLINE_HEIGHT;
      const x = (i * slot + (slot - width) / 2).toFixed(2);
      for (const s of this.series) {
        const value = Math.max(0, s.values[i] || 0);
        if (value <= 0) continue;
        const height = value * scale;
        base -= height;
        bars.push(
          svg`<rect
            class="histogram-bar"
            data-series=${s.name}
            x=${x}
            y=${base.toFixed(2)}
            width=${width.toFixed(2)}
            height=${height.toFixed(2)}
            fill=${`var(${s.color})`}
          ></rect>`
        );
      }
    }
    return renderSparklineSvg(this.label, bars, this.ids);
  }

  private renderTooltip() {
    const index = this.active;
    if (index == null || index >= this.count) return nothing;
    const start = this.starts[index];
    const share = bucketPosition(index, this.count, 'bar');
    // Anchored on the bar, flipped to its left past the middle so it stays
    // inside the card.
    const place =
      share > 0.5
        ? `right: ${((1 - share) * 100).toFixed(2)}%`
        : `left: ${(share * 100).toFixed(2)}%`;
    const total = stackAt(this.series, index);
    return html`<div
      class="tooltip"
      role="status"
      data-testid="histogram-tooltip"
      style=${place}
    >
      <div class="tooltip-title">
        ${start ? bucketRangeLabel(start, this.granularity) : ''}
      </div>
      ${this.series.map(
        (s) =>
          html`<div class="tooltip-row">
            <span class="name"
              ><span
                class="histogram-swatch"
                aria-hidden="true"
                style=${`background: var(${s.color})`}
              ></span
              >${s.name}</span
            >
            <strong
              >${s.values[index] === null ? 'Not measured' : Math.max(0, s.values[index] || 0).toLocaleString()}</strong
            >
          </div>`
      )}
      ${
        this.series.length > 1
          ? html`<div class="tooltip-row">
              <span class="name">Total</span>
              <strong>${total.toLocaleString()}</strong>
            </div>`
          : nothing
      }
    </div>`;
  }

  private renderLegend() {
    if (this.series.length < 2 && !this.legend) return nothing;
    return html`<div class="sparkline-legend" data-testid="histogram-legend">
      ${this.series.map(
        (s) =>
          html`<span class="legend-item"
            ><span
              class="histogram-swatch"
              aria-hidden="true"
              style=${`background: var(${s.color})`}
            ></span
            >${s.name}</span
          >`
      )}
    </div>`;
  }

  render() {
    if (this.count === 0) return nothing;
    return html`
      <div
        class="frame"
        tabindex="0"
        aria-label=${`${this.label}. Use the arrow keys to read each ${this.granularity}.`}
        @pointermove=${this.onPointerMove}
        @pointerleave=${this.onPointerLeave}
        @keydown=${this.onKeyDown}
        @blur=${this.onPointerLeave}
      >
        ${this.renderBars()} ${this.renderTooltip()}
      </div>
      ${renderTimeAxis(this.starts, this.granularity, 'bar')}
      ${this.renderLegend()}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'pulse-histogram': PulseHistogram;
  }
}
