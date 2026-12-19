import { expect, fixture, html } from '@open-wc/testing';

import './pulse-histogram.ts';
import type { PulseHistogram } from './pulse-histogram';
import { bucketRangeLabel, bucketTickLabel, tickIndices } from './chart-axis';

const STARTS = Array.from({ length: 30 }, (_, i) =>
  new Date(Date.UTC(2026, 10, 1 + i)).toISOString()
);
const series = [
  {
    name: 'Errors',
    values: STARTS.map((_, i) => (i === 12 ? 9 : 0)),
    color: '--sl-color-danger-500',
  },
  {
    name: 'Work',
    values: STARTS.map(() => 1),
    color: '--sl-color-success-500',
  },
  {
    name: 'Other calls',
    values: STARTS.map(() => 4),
    color: '--sl-color-primary-500',
  },
];

async function chart(): Promise<PulseHistogram> {
  const el = await fixture<PulseHistogram>(
    html`<pulse-histogram
      style="width: 300px"
      label="Tool calls per day"
      .series=${series}
      .starts=${STARTS}
      granularity="day"
    ></pulse-histogram>`
  );
  return el;
}

describe('pulse-histogram', () => {
  it('stacks every series per bucket in its own colour, with a legend', async () => {
    const el = await chart();
    const bars = [...el.shadowRoot!.querySelectorAll('rect.histogram-bar')];
    const fills = new Set(bars.map((bar) => bar.getAttribute('fill')));
    expect(fills).to.deep.equal(
      new Set([
        'var(--sl-color-danger-500)',
        'var(--sl-color-success-500)',
        'var(--sl-color-primary-500)',
      ])
    );
    const legend = el.shadowRoot!.querySelectorAll('.legend-item');
    expect([...legend].map((item) => item.textContent!.trim())).to.deep.equal([
      'Errors',
      'Work',
      'Other calls',
    ]);
  });

  it('labels the time axis with the first, last and evenly spaced days', async () => {
    const el = await chart();
    const ticks = [...el.shadowRoot!.querySelectorAll('.chart-tick')].map(
      (tick) => tick.textContent!.trim()
    );
    expect(ticks).to.deep.equal(['Nov 1', 'Nov 11', 'Nov 20', 'Nov 30']);
  });

  it('dates a spike and gives every series its count on hover', async () => {
    const el = await chart();
    const frame = el.shadowRoot!.querySelector('.frame') as HTMLElement;
    const rect = frame.getBoundingClientRect();
    frame.dispatchEvent(
      new PointerEvent('pointermove', {
        clientX: rect.left + (rect.width * 12.5) / 30,
        clientY: rect.top + 5,
        bubbles: true,
      })
    );
    await el.updateComplete;
    const tooltip = el.shadowRoot!.querySelector(
      '[data-testid="histogram-tooltip"]'
    );
    const text = tooltip!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Nov 13 (UTC day)');
    expect(text).to.contain('Errors 9');
    expect(text).to.contain('Work 1');
    expect(text).to.contain('Other calls 4');
    expect(text).to.contain('Total 14');
    frame.dispatchEvent(new PointerEvent('pointerleave'));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="histogram-tooltip"]')
    ).to.equal(null);
  });

  it('distinguishes an unmeasured bucket from a measured zero', async () => {
    const el = await chart();
    el.series = [
      { name: 'Calls', values: [null, 0, 1], color: '--sl-color-primary-500' },
    ];
    await el.updateComplete;
    const frame = el.shadowRoot!.querySelector('.frame')!;
    frame.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home' }));
    await el.updateComplete;
    const tooltip = () =>
      el.shadowRoot!.querySelector('[data-testid="histogram-tooltip"]')!
        .textContent!;
    expect(tooltip()).to.include('Not measured');
    frame.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
    await el.updateComplete;
    expect(tooltip()).not.to.include('Not measured');
  });

  it('reads bucket by bucket from the keyboard', async () => {
    const el = await chart();
    const frame = el.shadowRoot!.querySelector('.frame') as HTMLElement;
    frame.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home' }));
    frame.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="histogram-tooltip"]')!
        .textContent
    ).to.contain('Nov 2 (UTC day)');
  });
});

describe('chart-axis', () => {
  it('spreads at most four ticks from the first bucket to the last', () => {
    expect(tickIndices(30)).to.deep.equal([0, 10, 19, 29]);
    expect(tickIndices(2)).to.deep.equal([0, 1]);
    expect(tickIndices(1)).to.deep.equal([0]);
    expect(tickIndices(0)).to.deep.equal([]);
  });

  it('formats days and months in UTC, hours on the local clock', () => {
    expect(bucketTickLabel('2026-11-03T00:00:00Z', 'day')).to.equal('Nov 3');
    expect(bucketTickLabel('2026-11-01T00:00:00Z', 'month')).to.equal('Nov');
    expect(bucketRangeLabel('2026-11-01T00:00:00Z', 'month')).to.equal(
      'November 2026'
    );
    const hour = new Date(2026, 10, 30, 14);
    expect(bucketTickLabel(hour, 'hour')).to.equal('14:00');
    expect(bucketRangeLabel(hour, 'hour')).to.equal('Nov 30, 14:00 to 15:00');
  });
});
