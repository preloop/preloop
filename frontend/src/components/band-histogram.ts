/**
 * Bar histogram shared by the Overview bands.
 *
 * Bars are buttons, so a bucket can be selected with a pointer or keyboard.
 * Several series stack inside a bar. Every band on the page uses the same
 * window and bucket count, so their bars line up on one time axis.
 */
import { css, html, nothing, type TemplateResult } from 'lit';

export interface HistogramSeries {
  key: string;
  label: string;
  /** A CSS color, ideally a design token. */
  color: string;
  values: number[];
}

export interface HistogramOptions {
  series: HistogramSeries[];
  /** Tick text per bucket; only a few are shown. */
  ticks: string[];
  selected: number | null;
  onSelect: (index: number | null) => void;
  /** Accessible name of the chart. */
  label: string;
  /** Marker glyphs above each bucket (index -> titles). */
  markers?: Map<number, string[]>;
  height?: number;
}

/** Evenly spaced tick indexes, always including the last bucket. */
export function tickIndexes(count: number, wanted = 5): number[] {
  if (count <= 0) return [];
  if (count <= wanted) return [...Array(count).keys()];
  const step = (count - 1) / (wanted - 1);
  return [
    ...new Set([...Array(wanted).keys()].map((i) => Math.round(i * step))),
  ];
}

export function renderHistogram(options: HistogramOptions): TemplateResult {
  const count = options.ticks.length;
  const totals = [...Array(count).keys()].map((i) =>
    options.series.reduce((sum, s) => sum + (s.values[i] ?? 0), 0)
  );
  const max = Math.max(1, ...totals);
  const ticks = new Set(tickIndexes(count));
  const height = options.height ?? 64;
  return html`
    <div class="histogram" role="group" aria-label=${options.label}>
      <div class="bars" style="height: ${height}px">
        ${[...Array(count).keys()].map((i) => {
          const parts = options.series
            .map((s) => `${s.values[i] ?? 0} ${s.label.toLowerCase()}`)
            .join(', ');
          const marks = options.markers?.get(i) ?? [];
          const selected = options.selected === i;
          return html`<button
            type="button"
            class="bar ${selected ? 'selected' : ''} ${
              options.selected !== null && !selected ? 'dimmed' : ''
            }"
            aria-pressed=${selected ? 'true' : 'false'}
            aria-label="${options.ticks[i]}: ${parts}${
              marks.length ? `. ${marks.join('. ')}` : ''
            }"
            title="${options.ticks[i]}: ${parts}${
              marks.length ? `\n${marks.join('\n')}` : ''
            }"
            @click=${() => options.onSelect(selected ? null : i)}
          >
            ${
              marks.length
                ? html`<span class="marker" aria-hidden="true"></span>`
                : nothing
            }
            <span class="stack">
              ${options.series.map((s) => {
                const value = s.values[i] ?? 0;
                return value > 0
                  ? html`<span
                      class="segment"
                      style="height: ${(value / max) * 100}%; background: ${s.color}"
                    ></span>`
                  : nothing;
              })}
            </span>
          </button>`;
        })}
      </div>
      <div class="ticks" aria-hidden="true">
        ${[...Array(count).keys()].map(
          (i) =>
            html`<span class="tick"
              >${ticks.has(i) ? options.ticks[i] : ''}</span
            >`
        )}
      </div>
    </div>
  `;
}

export const histogramStyles = css`
  .histogram {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }
  .bars,
  .ticks {
    display: grid;
    grid-auto-flow: column;
    grid-auto-columns: minmax(0, 1fr);
    gap: 2px;
  }
  .bars {
    align-items: end;
    border-bottom: 1px solid var(--sl-color-neutral-200);
  }
  .bar {
    position: relative;
    height: 100%;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: pointer;
    display: flex;
    align-items: flex-end;
    border-radius: 2px 2px 0 0;
  }
  .bar:hover,
  .bar:focus-visible {
    background: var(--sl-color-neutral-100);
    outline: none;
  }
  .bar:focus-visible {
    box-shadow: 0 0 0 2px var(--sl-color-primary-500);
  }
  .bar.selected {
    background: var(--sl-color-primary-50);
  }
  .bar.dimmed .stack {
    opacity: 0.45;
  }
  .stack {
    display: flex;
    flex-direction: column-reverse;
    width: 100%;
    height: 100%;
    justify-content: flex-start;
  }
  .segment {
    display: block;
    width: 100%;
    min-height: 2px;
  }
  .segment:last-child {
    border-radius: 2px 2px 0 0;
  }
  .marker {
    position: absolute;
    top: -2px;
    left: 50%;
    width: 6px;
    height: 6px;
    margin-left: -3px;
    border-radius: 50%;
    background: var(--sl-color-warning-500);
    box-shadow: 0 0 0 1px var(--sl-color-neutral-0);
  }
  .ticks {
    font-size: var(--console-text-eyebrow, 0.6875rem);
    color: var(--console-meta-color);
    font-variant-numeric: tabular-nums;
  }
  /* Flex cells: an end label overflows inward, never past the card. */
  .tick {
    display: flex;
    justify-content: center;
    white-space: nowrap;
    min-width: 0;
  }
  .tick:first-child {
    justify-content: flex-start;
  }
  .tick:last-child {
    justify-content: flex-end;
  }
`;
