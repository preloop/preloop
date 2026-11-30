import { expect, fixture, html } from '@open-wc/testing';

import './delivery-card.ts';
import type { DeliveryCard } from './delivery-card';
import type { OverviewPulse, PulseDeliveryCounts } from '../overview-pulse-api';

function pulse(prior: PulseDeliveryCounts | null): OverviewPulse {
  return {
    since: '2026-11-01T00:00:00Z',
    until: '2026-12-01T00:00:00Z',
    granularity: 'day',
    buckets: ['2026-11-01T00:00:00Z', '2026-11-02T00:00:00Z'],
    activity: {
      activity: [0, 0],
      errors: [0, 0],
      activity_total: 0,
      errors_total: 0,
    },
    delivery: {
      total: 12,
      pull_requests: 9,
      merge_requests: 0,
      issues: 3,
      artifacts: 0,
      buckets: [5, 7],
      items: [],
      truncated: false,
      prior,
    },
    governance: { policy_blocks: 0, redactions: 0 },
  } as OverviewPulse;
}

const render = (p: OverviewPulse | null) =>
  fixture<DeliveryCard>(
    html`<delivery-card
      .pulse=${p}
      timeRange="this-month"
      rangePhrase="this month"
    ></delivery-card>`
  );

const text = (el: Element | null | undefined) =>
  (el?.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('delivery-card', () => {
  it('compares the total and each kind with the previous window like Usage', async () => {
    const el = await render(
      pulse({
        total: 10,
        pull_requests: 6,
        merge_requests: 0,
        issues: 4,
        artifacts: 0,
      })
    );
    const root = el.shadowRoot!;
    expect(text(root.querySelector('[data-testid="delivery-delta"]'))).to.equal(
      '▲ 20% vs prior month'
    );
    const kinds = [
      ...root.querySelectorAll('[data-testid="delivery-kind-delta"]'),
    ];
    expect(kinds.map(text)).to.deep.equal(['▲ 50%', '▼ 25%']);
  });

  it('prints no delta without a prior window', async () => {
    const el = await render(pulse(null));
    expect(
      el.shadowRoot!.querySelector('[data-testid="delivery-delta"]')
    ).to.equal(null);
    const none = await render(
      pulse({
        total: 0,
        pull_requests: 0,
        merge_requests: 0,
        issues: 0,
        artifacts: 0,
      })
    );
    expect(
      none.shadowRoot!.querySelector('[data-testid="delivery-delta"]')
    ).to.equal(null);
  });

  it('draws its histogram on the shared time axis', async () => {
    const el = await render(pulse(null));
    const chart = el.shadowRoot!.querySelector('pulse-histogram')!;
    await chart.updateComplete;
    expect(chart.starts).to.have.length(2);
    expect(chart.shadowRoot!.querySelectorAll('.chart-tick')).to.have.length(2);
  });
});
