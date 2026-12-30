import { css, html, nothing, svg } from 'lit';
import type { BriefingSection } from '../console-briefing-api';
import { formatCountExact } from '../utils/count-format';

type Values = readonly (number | null)[];
export interface Lane {
  name: string;
  values: Values;
  danger?: boolean;
  strip?: boolean;
  partial?: Values;
  failures?: Values;
  format?: (value: number) => string;
}

export function failureLanes(
  name: string,
  values: Values,
  failed?: Values
): Lane[] {
  const lanes: Lane[] = [{ name, values }];
  if (failed) {
    lanes[0].failures = failed;
    lanes.push({
      name: name.replace(/s$/, '') + ' failure rate',
      values: values.map((n, i) =>
        n && failed[i] != null ? failed[i]! / n : null
      ),
      danger: true,
      strip: true,
      format: (n) =>
        n.toLocaleString(undefined, {
          style: 'percent',
          maximumSignificantDigits: 3,
        }),
    });
  }
  return lanes;
}

/** All lanes share bucket boundaries. The native slider exposes one reading at a time. */
export function briefingChart(
  data: BriefingSection<object, object>,
  lanes: Lane[],
  label: string,
  key = '',
  extra: Lane[] = []
) {
  const count = lanes[0]?.values.length;
  if (!count) return nothing;
  const date = new Intl.DateTimeFormat(undefined, {
    timeZone: 'UTC',
    month: 'short',
    ...(data.range === '1y' ? { year: 'numeric' } : { day: 'numeric' }),
    ...(data.range === '24h' || data.range === 'today'
      ? { hour: 'numeric', minute: '2-digit' }
      : {}),
  });
  const labels = Array.from({ length: count }, (_, i) =>
    [
      data.buckets[i]
        ? date.format(new Date(data.buckets[i])) + ' UTC'
        : String(i + 1),
      ...[...lanes, ...extra].map(
        (l) =>
          l.name +
          ' ' +
          (l.values[i] == null
            ? 'Not measured'
            : (l.format ?? formatCountExact)(l.values[i]!)) +
          (l.failures ? ' · Failed ' + (l.failures[i] ?? 'Not measured') : '') +
          (l.partial?.[i] != null ? ' · Known prices only' : '')
      ),
    ].join(' · ')
  );
  const inspect = (e: Event) => {
    const slider = e.currentTarget as HTMLInputElement;
    const plot = slider.parentElement!;
    if (e instanceof PointerEvent) {
      const box = slider.getBoundingClientRect();
      slider.value = String(
        Math.floor((count * (e.clientX - box.left)) / box.width)
      );
    }
    const i = slider.valueAsNumber;
    slider.setAttribute('aria-valuetext', labels[i]);
    const output = plot.querySelector('output')!;
    output.textContent = labels[i];
    // Keep the reading on screen when the first row has scrolled away.
    const box = plot.getBoundingClientRect();
    output.style.bottom = box.top < output.offsetHeight ? '0' : '100%';
    plot.style.setProperty('--cursor', ((i + 0.5) * 100) / count + '%');
  };
  return html`<figure
    class="series"
    style=${'max-width:' + Math.min(640, count * 30) + 'px'}
  >
    <div class="plot">
      ${lanes.map((l) => {
        const scale = Math.max(...l.values.map((n) => n ?? 0));
        return html`${lanes.length > 1 ? html`<div class="meta lane">${l.name} <span>${l.values.some((n) => n != null) ? 'Peak ' + (l.format ?? formatCountExact)(scale) : 'Not measured'}</span></div>` : nothing}
          <svg
            viewBox="0 0 ${count * 10} 60"
            preserveAspectRatio="none"
            role="img"
            aria-label=${lanes.length === 1 ? label : l.name}
            class=${l.strip ? 'danger strip' : l.danger ? 'danger' : ''}
          >
            ${l.values.map((n, i) => {
              if (n == null) return nothing;
              const height = n === 0 ? 1 : Math.max(3, (58 * n) / scale);
              return svg`<rect class=${l.partial?.[i] != null ? 'partial' : 'complete'} x=${10 * i + 1.5} y=${60 - height} width="7" height=${height}><title>${labels[i]}</title></rect>`;
            })}
          </svg>`;
      })}
      <input
        type="range"
        min="0"
        max=${count - 1}
        .value=${String(count - 1)}
        aria-label=${label}
        aria-valuetext=${labels[count - 1]}
        @pointerenter=${inspect}
        @pointermove=${inspect}
        @input=${inspect}
        @focus=${inspect}
      />
      <output aria-hidden="true">${labels[count - 1]}</output>
    </div>
    <figcaption class="meta">
      <span>${date.format(new Date(data.since))} UTC</span><span>Now</span>
    </figcaption>
    ${key ? html`<div class="meta key">${key}</div>` : nothing}
  </figure>`;
}

export const chartStyles = css`
  :host {
    container-type: inline-size;
  }
  .chart-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sl-spacing-large) var(--sl-spacing-x-large);
    margin-bottom: var(--sl-spacing-medium);
  }
  @container (max-width:40rem) {
    .chart-grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  figure.series {
    margin: 0;
    min-width: 0;
    width: 100%;
    justify-self: end;
  }
  .plot {
    position: relative;
  }
  .plot svg {
    display: block;
    width: 100%;
    height: 5rem;
    color: var(--sl-color-primary-500);
    fill: currentColor;
    border-bottom: 1px solid var(--sl-color-neutral-300);
  }
  .plot svg.strip {
    height: 22px;
  }
  .plot svg.danger {
    color: var(--sl-color-danger-500);
  }
  .plot rect.partial {
    fill-opacity: 0.3;
    stroke: currentColor;
    vector-effect: non-scaling-stroke;
  }
  .plot input {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    opacity: 0;
    margin: 0;
    cursor: crosshair;
  }
  .plot:focus-within {
    outline: 2px solid var(--sl-color-primary-500);
  }
  .plot output {
    display: none;
    position: absolute;
    bottom: 100%;
    inset-inline: 0;
    pointer-events: none;
    overflow-wrap: anywhere;
    background: var(--console-surface);
    color: var(--sl-color-neutral-900);
    padding: var(--sl-spacing-small);
    border: 1px solid var(--console-hairline);
    z-index: 2;
    font-size: var(--console-text-meta);
  }
  .plot:is(:hover, :focus-within) output {
    display: block;
  }
  .plot:is(:hover, :focus-within)::after {
    content: '';
    position: absolute;
    inset-block: 0;
    left: var(--cursor);
    border-left: 1px dashed currentColor;
    pointer-events: none;
  }
  .series figcaption,
  .lane {
    display: flex;
    justify-content: space-between;
  }
  .lane {
    margin-top: var(--sl-spacing-x-small);
  }
`;
