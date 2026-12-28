import { css, html, svg, type TemplateResult } from 'lit';
import { selectArrowStyles } from '../styles/page-frame';

/**
 * Home's miniature trend: a static, unfilled line with a text equivalent.
 * A missing bucket breaks the line (no interpolation through a gap), and
 * fewer than two observations reserve the same box, empty.
 */
export const TREND_WIDTH = 104;
export const TREND_HEIGHT = 24;

/** Line segments between gaps, each as an SVG `points` string. */
export function trendSegments(
  series: readonly (number | null)[] | undefined,
  includeIsolated = false
): string[] {
  const values = series ?? [];
  const known = values.filter((v): v is number => v != null);
  if (known.length < 2) return [];
  const max = Math.max(...known);
  const min = Math.min(...known);
  const span = max - min || 1;
  const step = values.length > 1 ? TREND_WIDTH / (values.length - 1) : 0;
  const segments: string[] = [];
  let points: string[] = [];
  const finish = (): void => {
    if (points.length > 1 || (includeIsolated && points.length))
      segments.push(points.join(' '));
    points = [];
  };
  values.forEach((value, i) => {
    if (value == null) {
      finish();
      return;
    }
    const x = (i * step).toFixed(1);
    // A level series sits in the middle: flat is not "at zero".
    const y =
      max === min
        ? (TREND_HEIGHT / 2).toFixed(1)
        : (
            TREND_HEIGHT -
            2 -
            ((value - min) / span) * (TREND_HEIGHT - 4)
          ).toFixed(1);
    points.push(`${x},${y}`);
  });
  finish();
  return segments;
}

/** Keep isolated samples visible without suggesting values between them. */
export function trendMarks(
  series: readonly (number | null)[] | undefined
): TemplateResult[] {
  return trendSegments(series, true).map((points) => {
    if (points.includes(' '))
      return svg`<polyline points=${points} fill="none" vector-effect="non-scaling-stroke"></polyline>`;
    const [x, y] = points.split(',');
    return svg`<circle cx=${x} cy=${y} r="1" stroke="none" fill="currentColor"></circle>`;
  });
}

export function renderTrend(
  series: readonly (number | null)[] | undefined,
  label: string
): TemplateResult {
  const marks = trendMarks(series);
  if (!marks.length)
    return html`<span class="trend" role="img" aria-label=${label}></span>`;
  return html`<svg
    class="trend"
    viewBox="0 0 ${TREND_WIDTH} ${TREND_HEIGHT}"
    preserveAspectRatio="none"
    role="img"
    aria-label=${label}
  >
    ${marks}
  </svg>`;
}

export const trendStyles = css`
  .trend {
    display: block;
    inline-size: 6.5rem;
    block-size: 1.5rem;
    color: var(--console-meta-color);
    stroke: currentColor;
    stroke-width: 1.25;
    stroke-linejoin: round;
    stroke-linecap: round;
  }
`;

/** Styles every expanded section body shares, so they read as one surface. */
export const briefingBodyStyles = css`
  :host {
    display: block;
    font-size: var(--console-text-body);
  }
  a {
    color: var(--console-link-color);
  }
  .meta {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    font-variant-numeric: tabular-nums;
  }
  .bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
    margin-bottom: var(--sl-spacing-small);
  }
  .bar .end {
    margin-inline-start: auto;
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
  }
  select,
  button.quiet {
    font: inherit;
    font-size: var(--console-text-meta);
    color: inherit;
    background: var(--sl-input-background-color, transparent);
    border: 1px solid var(--sl-input-border-color, var(--console-hairline));
    border-radius: var(--sl-border-radius-medium);
    min-height: 2rem;
    padding: 0 var(--sl-spacing-x-small);
  }
  /* The select of the page bar, not the browser's: one border, one arrow. */
  select {
    border-color: var(--console-button-border);
    background-color: transparent;
    padding-inline-start: 10px;
    ${selectArrowStyles}
  }
  button.link {
    font: inherit;
    font-size: inherit;
    color: var(--console-link-color);
    background: none;
    border: 0;
    padding: 0;
    cursor: pointer;
  }
  button.link:hover {
    text-decoration: underline;
  }
  ul.list {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  ul.list > li {
    border-top: 1px solid var(--console-hairline);
    padding: var(--sl-spacing-x-small) 0;
  }
  ul.list > li:first-child {
    border-top: 0;
  }
  .facts {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(9rem, 1fr));
    gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
    margin: 0 0 var(--sl-spacing-small);
  }
  .facts div {
    min-width: 0;
  }
  .facts dt {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .facts dd {
    margin: 0;
    font-variant-numeric: tabular-nums;
    overflow-wrap: anywhere;
  }
  .note {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    margin: var(--sl-spacing-x-small) 0 0;
  }
  .error {
    display: flex;
    gap: var(--sl-spacing-small);
    align-items: center;
  }
  .busy {
    opacity: 0.6;
  }
  :host {
    overflow-wrap: anywhere;
    min-width: 0;
  }
  select {
    min-width: 0;
    max-width: 100%;
  }
  a {
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  @media (max-width: 767px), (pointer: coarse) {
    a,
    button.link {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
      min-width: 44px;
    }
    select,
    button.quiet {
      min-height: 44px;
    }
  }
`;
