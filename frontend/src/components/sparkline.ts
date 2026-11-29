import { css, html, nothing, svg } from 'lit';

/**
 * The console's one trend chart, shared by the Overview Usage card and the
 * Budget health card so the two read as one system: a 100x40 viewBox
 * stretched to the card width, a primary line over a 12% area, a dashed
 * projection over a hatched area, a thin "now" marker and a legend that
 * says which part is data and which is a guess.
 */
export const SPARKLINE_WIDTH = 100;
export const SPARKLINE_HEIGHT = 40;

let sparklineSeq = 0;

/** Unique clip and hatch ids for one chart instance (ids cross no shadow root). */
export function sparklineIds(prefix: string): { clip: string; hatch: string } {
  sparklineSeq += 1;
  return {
    clip: `${prefix}-sparkline-clip-${sparklineSeq}`,
    hatch: `${prefix}-sparkline-hatch-${sparklineSeq}`,
  };
}

/** y for `value` on a chart whose top is `max`, with 2 units of headroom. */
export function sparklineY(value: number, max: number): number {
  return Number(
    (
      SPARKLINE_HEIGHT -
      (value / (max || 1)) * (SPARKLINE_HEIGHT - 4) -
      2
    ).toFixed(2)
  );
}

export const sparklineStyles = css`
  .sparkline {
    display: block;
    width: 100%;
    height: 40px;
  }

  /* Says which part of the chart is data and which is a guess. */
  .sparkline-legend {
    align-items: center;
    color: var(--console-meta-color);
    display: flex;
    flex-wrap: wrap;
    font-size: 0.75rem;
    gap: var(--sl-spacing-x-small);
    margin-top: var(--sl-spacing-2x-small);
    font-variant-numeric: tabular-nums;
  }

  /* Ticks: the first bucket, the y scale and the last bucket. */
  .sparkline-axis {
    color: var(--console-meta-color);
    display: flex;
    font-size: 0.75rem;
    font-variant-numeric: tabular-nums;
    gap: var(--sl-spacing-x-small);
    justify-content: space-between;
    margin-top: var(--sl-spacing-2x-small);
  }

  .sparkline-tick {
    white-space: nowrap;
  }

  .sparkline-tick.peak {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .legend-item {
    align-items: center;
    display: inline-flex;
    gap: var(--sl-spacing-2x-small);
    white-space: nowrap;
  }

  .legend-total {
    flex-basis: 100%;
  }

  .legend-swatch {
    display: inline-block;
    height: 0;
    vertical-align: middle;
    width: 16px;
    border-top: 2px solid var(--sl-color-primary-500);
  }

  .legend-swatch.dashed {
    border-top-style: dashed;
    border-top-color: var(--sl-color-primary-400);
  }

  .legend-swatch.limit {
    border-top: 1px dashed var(--sl-color-neutral-500);
  }

  .legend-swatch.soft {
    border-top: 1px dashed var(--sl-color-warning-500);
  }

  /* One deliberate motion: the trend reveals itself once, left to right, on
     the paint that first has data. A clip rectangle grows across the chart
     and uncovers the line and the area together, so they always end at the
     same x. Under prefers-reduced-motion the chart is simply there. */
  .sparkline-reveal {
    transform-origin: 0 0;
  }

  @media (prefers-reduced-motion: no-preference) {
    .sparkline-reveal {
      animation: sparkline-reveal 300ms ease-out both;
    }
  }

  @keyframes sparkline-reveal {
    from {
      transform: scaleX(0);
    }
    to {
      transform: scaleX(1);
    }
  }
`;

/** One svg, one clip: the reveal uncovers data and projection together. */
export function renderSparklineSvg(
  label: string,
  shapes: unknown,
  ids: { clip: string; hatch: string },
  className = 'sparkline'
) {
  const width = SPARKLINE_WIDTH;
  const height = SPARKLINE_HEIGHT;
  return html`
    <svg
      class=${className}
      viewBox="0 0 ${width} ${height}"
      preserveAspectRatio="none"
      role="img"
      aria-label=${label}
    >
      <defs>
        <clipPath id=${ids.clip}>
          <!-- A little taller than the viewBox so the stroke is never
               clipped at the top or bottom edge. -->
          <rect
            class="sparkline-reveal"
            x="0"
            y="-4"
            width=${width}
            height=${height + 8}
          ></rect>
        </clipPath>
        <pattern
          id=${ids.hatch}
          patternUnits="userSpaceOnUse"
          width="2"
          height="4"
          patternTransform="rotate(45)"
        >
          <rect
            width="0.6"
            height="4"
            fill="var(--sl-color-primary-500)"
            opacity="0.35"
          ></rect>
        </pattern>
      </defs>
      <g class="sparkline-shapes" clip-path="url(#${ids.clip})">${shapes}</g>
    </svg>
  `;
}

export type SparklineBucket = 'hour' | 'day' | 'month';

/**
 * A bucket start as a tick label: "14:00" for hours, "Nov 22" for days,
 * "Nov" for months. Hours are shown in the viewer's time zone; day and
 * month buckets are UTC calendar dates and are not shifted across zones.
 */
export function sparklineTickLabel(
  start: string,
  bucket: SparklineBucket
): string {
  // Day and month buckets are UTC calendar dates; a full timestamp
  // ("2026-11-29T00:00:00Z") is read as that date, not as an instant, so
  // viewers west of UTC do not see the day or month before.
  const day =
    bucket !== 'hour' && /^\d{4}-\d{2}-\d{2}(T|$)/.test(start)
      ? start.slice(0, 10)
      : null;
  const dateOnly = day !== null || /^\d{4}-\d{2}-\d{2}$/.test(start);
  const parsed = new Date(dateOnly ? `${day ?? start}T00:00:00` : start);
  if (Number.isNaN(parsed.getTime())) return start;
  if (bucket === 'hour') {
    return parsed.toLocaleTimeString(undefined, {
      hour: '2-digit',
      minute: '2-digit',
    });
  }
  if (bucket === 'month') {
    return parsed.toLocaleDateString(undefined, { month: 'short' });
  }
  return parsed.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
  });
}

/**
 * One transparent column per bucket carrying a native tooltip, so hovering
 * any of the three Overview charts names the bucket and its value.
 */
export function sparklineHitAreas(titles: string[]) {
  if (titles.length === 0) return nothing;
  const slot = SPARKLINE_WIDTH / titles.length;
  return titles.map(
    (title, index) => svg`<rect
      class="sparkline-hit"
      x=${(index * slot).toFixed(2)}
      y="0"
      width=${slot.toFixed(2)}
      height=${SPARKLINE_HEIGHT}
      fill="transparent"
      pointer-events="all"
    ><title>${title}</title></rect>`
  );
}

/**
 * The tick row under a chart: the first bucket on the left, the y scale
 * (the peak and when it happened) in the middle, the last bucket on the
 * right. Shared by Usage, Activity and Failures and denials.
 */
export function renderSparklineAxis(ticks: {
  start: string;
  end: string;
  peak: string;
}) {
  return html`<div class="sparkline-axis" data-testid="sparkline-axis">
    <span class="sparkline-tick start">${ticks.start}</span>
    <span class="sparkline-tick peak">${ticks.peak}</span>
    <span class="sparkline-tick end">${ticks.end}</span>
  </div>`;
}

/**
 * Counts per bucket drawn exactly as the Usage trend: a primary line over a
 * 12% area on the 100x40 stretched viewBox, from zero so a quiet bucket
 * reads as zero, with the shared tick row and per-bucket tooltips. Returns
 * null when every bucket is empty: the caller shows no chart rather than a
 * flat one.
 */
export function renderSparklineCounts(options: {
  label: string;
  values: number[];
  starts: string[];
  bucket: SparklineBucket;
  noun: string;
  ids: { clip: string; hatch: string };
  formatValue?: (value: number) => string;
  /** The last bucket holds now: label it "now" and say "in the last hour". */
  endIsNow?: boolean;
}) {
  const { values, starts, bucket, noun } = options;
  const format = options.formatValue ?? ((value: number) => String(value));
  const max = Math.max(0, ...values);
  if (values.length === 0 || max <= 0) return null;
  const width = SPARKLINE_WIDTH;
  const height = SPARKLINE_HEIGHT;
  // One bucket still draws a line: it spans the chart at its value.
  const series = values.length === 1 ? [values[0], values[0]] : values;
  const step = width / (series.length - 1);
  const points = series.map(
    (value, index) => `${(index * step).toFixed(2)},${sparklineY(value, max)}`
  );
  const titles = values.map(
    (value, index) =>
      `${format(value)} ${noun}, ${sparklineTickLabel(starts[index] ?? '', bucket)}`
  );
  const peakIndex = values.indexOf(max);
  const chart = renderSparklineSvg(
    options.label,
    svg`<polygon
        class="sparkline-area"
        points=${`0,${height} ${points.join(' ')} ${width},${height}`}
        fill="var(--sl-color-primary-500)"
        opacity="0.12"
      ></polygon>
      <polyline
        class="sparkline-line"
        points=${points.join(' ')}
        fill="none"
        stroke="var(--sl-color-primary-500)"
        stroke-width="1.5"
        vector-effect="non-scaling-stroke"
      ></polyline>
      ${sparklineHitAreas(titles)}`,
    options.ids
  );
  const lastIndex = values.length - 1;
  const first = starts[0] ?? '';
  const axis = renderSparklineAxis({
    // Hours span midnight: the first tick names its day too.
    start:
      bucket === 'hour'
        ? `${sparklineTickLabel(first, 'day')} ${sparklineTickLabel(first, 'hour')}`
        : sparklineTickLabel(first, bucket),
    end: options.endIsNow
      ? 'now'
      : sparklineTickLabel(starts[lastIndex] ?? '', bucket),
    peak:
      options.endIsNow && peakIndex === lastIndex
        ? `${format(max)} in the last ${bucket}`
        : `Peak ${format(max)} per ${bucket}, ${sparklineTickLabel(
            starts[peakIndex] ?? '',
            bucket
          )}`,
  });
  return html`${chart}${axis}`;
}
