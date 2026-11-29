import { expect } from '@open-wc/testing';
import { render } from 'lit';
import {
  renderSparklineCounts,
  sparklineIds,
  sparklineTickLabel,
} from './sparkline';

const STARTS = [
  '2026-11-29T10:00:00Z',
  '2026-11-29T11:00:00Z',
  '2026-11-29T12:00:00Z',
];

function draw(values: number[], endIsNow = false): HTMLElement {
  const host = document.createElement('div');
  const chart = renderSparklineCounts({
    endIsNow,
    label: 'Failures per hour',
    values,
    starts: STARTS,
    bucket: 'hour',
    noun: 'failures',
    ids: sparklineIds('t'),
  });
  if (chart) render(chart, host);
  return host;
}

describe('renderSparklineCounts', () => {
  it('draws the Usage line and area on the same viewBox', () => {
    const host = draw([0, 0, 12]);
    const svgEl = host.querySelector('svg.sparkline')!;
    expect(svgEl.getAttribute('viewBox')).to.equal('0 0 100 40');
    expect(svgEl.getAttribute('aria-label')).to.equal('Failures per hour');
    expect(host.querySelector('rect.sparkline-bar')).to.equal(null);
    const line = svgEl.querySelector('polyline.sparkline-line')!;
    expect(line.getAttribute('stroke')).to.equal('var(--sl-color-primary-500)');
    // Zero sits on the baseline, the peak reaches the headroom.
    expect(line.getAttribute('points')).to.equal('0.00,38 50.00,38 100.00,2');
    expect(
      svgEl.querySelector('polygon.sparkline-area')!.getAttribute('opacity')
    ).to.equal('0.12');
  });

  it('gives the spike a y scale, time ticks and per-bucket tooltips', () => {
    const host = draw([0, 0, 12]);
    const ticks = Array.from(host.querySelectorAll('.sparkline-tick')).map(
      (tick) => tick.textContent!.trim()
    );
    const last = sparklineTickLabel(STARTS[2], 'hour');
    const first = `${sparklineTickLabel(STARTS[0], 'day')} ${sparklineTickLabel(STARTS[0], 'hour')}`;
    expect(ticks).to.deep.equal([first, `Peak 12 per hour, ${last}`, last]);
    const titles = Array.from(host.querySelectorAll('rect.sparkline-hit')).map(
      (rect) => rect.querySelector('title')!.textContent
    );
    expect(titles).to.have.length(3);
    expect(titles[2]).to.equal(`12 failures, ${last}`);
  });

  it('reads a spike in the current bucket as "N in the last hour"', () => {
    const ticks = Array.from(
      draw([0, 0, 12], true).querySelectorAll('.sparkline-tick')
    ).map((tick) => tick.textContent!.trim());
    expect(ticks.slice(1)).to.deep.equal(['12 in the last hour', 'now']);
    const older = Array.from(
      draw([12, 0, 1], true).querySelectorAll('.sparkline-tick')
    ).map((tick) => tick.textContent!.trim());
    expect(older[1]).to.match(/^Peak 12 per hour, /);
  });

  it('draws nothing when every bucket is empty', () => {
    const empty = {
      label: 'Events',
      starts: [],
      bucket: 'day' as const,
      noun: 'events',
      ids: sparklineIds('t'),
    };
    expect(renderSparklineCounts({ ...empty, values: [0, 0] })).to.equal(null);
    expect(renderSparklineCounts({ ...empty, values: [] })).to.equal(null);
  });

  it('labels calendar days without shifting them across zones', () => {
    expect(sparklineTickLabel('2026-11-22', 'day')).to.contain('22');
    // The histogram sends UTC midnights; they stay on their own date and
    // month whatever the viewer's offset.
    const day = sparklineTickLabel('2026-11-29T00:00:00Z', 'day');
    expect(day).to.equal(
      new Date(2026, 10, 29).toLocaleDateString(undefined, {
        month: 'short',
        day: 'numeric',
      })
    );
    expect(sparklineTickLabel('2026-11-01T00:00:00Z', 'month')).to.equal(
      new Date(2026, 10, 1).toLocaleDateString(undefined, { month: 'short' })
    );
  });
});
