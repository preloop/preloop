import { expect } from '@open-wc/testing';
import { render } from 'lit';
import { renderSparklineBars, sparklineIds } from './sparkline';

function draw(values: number[]): HTMLElement {
  const host = document.createElement('div');
  const chart = renderSparklineBars(
    'Events per day',
    values,
    sparklineIds('t')
  );
  if (chart) render(chart, host);
  return host;
}

describe('renderSparklineBars', () => {
  it('draws one bar per non-empty bucket on the Usage chart viewBox', () => {
    const host = draw([2, 0, 4]);
    const svgEl = host.querySelector('svg.sparkline');
    expect(svgEl?.getAttribute('viewBox')).to.equal('0 0 100 40');
    expect(svgEl?.getAttribute('aria-label')).to.equal('Events per day');
    const bars = host.querySelectorAll('rect.sparkline-bar');
    expect(bars.length).to.equal(2);
    // The tallest bucket reaches the top headroom; half of it is half as tall.
    const [half, full] = Array.from(bars).map((bar) =>
      Number(bar.getAttribute('height'))
    );
    expect(full).to.be.closeTo(36, 0.01);
    expect(half).to.be.closeTo(18, 0.01);
    expect(bars[0].getAttribute('fill')).to.equal(
      'var(--sl-color-primary-500)'
    );
    // Zero is the line the Usage trend draws at zero, across the chart.
    const base = host.querySelector('line.sparkline-baseline')!;
    expect(base.getAttribute('y1')).to.equal('38');
    expect(base.getAttribute('stroke')).to.equal('var(--sl-color-primary-500)');
  });

  it('draws nothing when every bucket is empty', () => {
    expect(
      renderSparklineBars('Events', [0, 0, 0], sparklineIds('t'))
    ).to.equal(null);
    expect(renderSparklineBars('Events', [], sparklineIds('t'))).to.equal(null);
  });
});
