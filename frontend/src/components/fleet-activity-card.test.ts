import { expect } from '@open-wc/testing';

import './fleet-activity-card.ts';
import type { FleetActivityCard } from './fleet-activity-card';
import type { OverviewPulse } from '../overview-pulse-api';

function pulse(
  activity: number[],
  errors: number[],
  buckets: number[],
  callBuckets: number[]
): OverviewPulse {
  return {
    granularity: 'day',
    activity: {
      activity,
      errors,
      activity_total: activity.reduce((a, b) => a + b, 0),
      errors_total: errors.reduce((a, b) => a + b, 0),
    },
    delivery: {
      total: buckets.reduce((a, b) => a + b, 0),
      pull_requests: 0,
      merge_requests: 0,
      issues: 0,
      artifacts: 0,
      buckets,
      call_buckets: callBuckets,
      items: [],
      truncated: false,
    },
    governance: { policy_blocks: 0, redactions: 0 },
  } as unknown as OverviewPulse;
}

function card(p: OverviewPulse): FleetActivityCard {
  const el = document.createElement('fleet-activity-card') as FleetActivityCard;
  el.pulse = p;
  return el;
}

const byName = (el: FleetActivityCard) =>
  Object.fromEntries(el.series.map((s) => [s.name, s.values]));

describe('fleet-activity-card series', () => {
  it('draws call outputs as work inside the action total', () => {
    const series = byName(card(pulse([5], [1], [4], [2])));
    expect(series['Work delivered']).to.deep.equal([2]);
    expect(series['Activity']).to.deep.equal([3]);
    expect(series['Errors and denials']).to.deep.equal([1]);
  });

  it('never draws more work than actions, nor a negative bar', () => {
    const series = byName(card(pulse([1], [0], [6], [4])));
    expect(series['Work delivered']).to.deep.equal([1]);
    expect(series['Activity']).to.deep.equal([0]);
  });

  it('shows every delivered output under Work', () => {
    const el = card(pulse([5], [0], [4], [2]));
    el.filter = 'work';
    expect(byName(el)['Work delivered']).to.deep.equal([4]);
  });
});
