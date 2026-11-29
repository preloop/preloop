import { css, html, nothing, svg } from 'lit';
import {
  SPARKLINE_HEIGHT,
  SPARKLINE_WIDTH,
  renderSparklineSvg,
  sparklineIds,
} from './sparkline';

/**
 * The Overview's count histograms (Fleet activity, Delivery).
 *
 * They are drawn in the Usage chart's own frame so the three read as one
 * system: the same 100x40 viewBox stretched to the card width at 40px, no
 * axis and no tick labels, the same one-time reveal, an `aria-label` that
 * says what the bars are, and the legend underneath in the Usage legend's
 * type. Usage's primary blue is ordinary activity; the only other colours
 * are success for delivered work and danger for errors, because those are
 * the two states the console colours anywhere else.
 */
export interface HistogramSeries {
  /** Legend text; the total is printed by the card, not here. */
  name: string;
  values: number[];
  /** A Shoelace colour token, e.g. `--sl-color-primary-500`. */
  color: string;
  /** Bar opacity; the stack reads bottom up from the strongest colour. */
  opacity?: number;
}

/** Height of the tallest bar, as a share of the frame. */
const HEADROOM = 4;
/** Space between bars, in viewBox units of a 100-wide frame. */
const GAP_RATIO = 0.25;

export { sparklineIds as histogramIds };

/**
 * Stacked bars, one per bucket, bottom up in series order.
 *
 * Every series has the same length (the window's bucket count). A bucket
 * whose stack is zero draws nothing, so an empty window draws an empty
 * frame; callers show their empty state instead of calling this.
 */
export function renderHistogram(
  label: string,
  series: HistogramSeries[],
  ids: { clip: string; hatch: string }
) {
  const count = Math.max(0, ...series.map((s) => s.values.length));
  if (count === 0) return nothing;
  const totals = Array.from({ length: count }, (_, i) =>
    series.reduce((sum, s) => sum + Math.max(0, s.values[i] || 0), 0)
  );
  const max = Math.max(...totals);
  if (max <= 0) return nothing;
  const slot = SPARKLINE_WIDTH / count;
  const width = Math.max(slot * (1 - GAP_RATIO), 0.2);
  const scale = (SPARKLINE_HEIGHT - HEADROOM) / max;
  const bars: unknown[] = [];
  for (let i = 0; i < count; i += 1) {
    let base = SPARKLINE_HEIGHT;
    const x = (i * slot + (slot - width) / 2).toFixed(2);
    for (const s of series) {
      const value = Math.max(0, s.values[i] || 0);
      if (value <= 0) continue;
      const height = value * scale;
      base -= height;
      bars.push(
        svg`<rect
          class="histogram-bar"
          x=${x}
          y=${base.toFixed(2)}
          width=${width.toFixed(2)}
          height=${height.toFixed(2)}
          fill=${`var(${s.color})`}
          opacity=${s.opacity ?? 1}
        ></rect>`
      );
    }
  }
  return renderSparklineSvg(label, bars, ids);
}

/** The legend under a histogram: one swatch and name per series. */
export function renderHistogramLegend(series: HistogramSeries[]) {
  if (series.length < 2) return nothing;
  return html`<div class="sparkline-legend histogram-legend">
    ${series.map(
      (s) =>
        html`<span class="legend-item"
          ><span
            class="histogram-swatch"
            aria-hidden="true"
            style=${`background: var(${s.color}); opacity: ${s.opacity ?? 1}`}
          ></span
          >${s.name}</span
        >`
    )}
  </div>`;
}

export const histogramStyles = css`
  .histogram-swatch {
    border-radius: 2px;
    display: inline-block;
    height: 8px;
    width: 8px;
  }
`;
