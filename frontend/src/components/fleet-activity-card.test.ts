import { expect, fixture, html } from '@open-wc/testing';

import './fleet-activity-card.ts';
import {
  FLEET_DEFINITION,
  fleetHistoryHref,
  type FleetActivityCard,
} from './fleet-activity-card';
import { matchesFeedFilter, type FeedEvent } from './activity-feed';
import type { OverviewPulse } from '../overview-pulse-api';

const SINCE = '2026-11-01T00:00:00Z';
const UNTIL = '2026-12-01T00:00:00Z';

function pulse(
  activity: number[],
  errors: number[],
  work: number[]
): OverviewPulse {
  const sum = (values: number[]) => values.reduce((a, b) => a + b, 0);
  return {
    since: SINCE,
    until: UNTIL,
    granularity: 'day',
    buckets: activity.map((_, i) => `2026-11-0${i + 1}T00:00:00Z`),
    activity: {
      activity,
      errors,
      work,
      activity_total: sum(activity),
      errors_total: sum(errors),
      work_total: sum(work),
      definition: FLEET_DEFINITION,
    },
    delivery: {
      total: 0,
      pull_requests: 0,
      merge_requests: 0,
      issues: 0,
      artifacts: 0,
      buckets: activity.map(() => 0),
      items: [],
      truncated: false,
    },
    governance: { policy_blocks: 0, redactions: 0 },
  } as OverviewPulse;
}

function card(p: OverviewPulse): FleetActivityCard {
  const el = document.createElement('fleet-activity-card') as FleetActivityCard;
  el.pulse = p;
  return el;
}

const byName = (el: FleetActivityCard) =>
  Object.fromEntries(el.series.map((s) => [s.name, s]));

describe('fleet-activity-card series', () => {
  it('stacks errors red, work green and the other calls blue under All', () => {
    const series = byName(card(pulse([5, 1], [1, 0], [2, 3])));
    expect(Object.keys(series)).to.deep.equal([
      'Errors',
      'Work',
      'Other calls',
    ]);
    expect(series['Errors'].values).to.deep.equal([1, 0]);
    expect(series['Errors'].color).to.equal('--sl-color-danger-500');
    expect(series['Work'].values).to.deep.equal([2, 3]);
    expect(series['Work'].color).to.equal('--sl-color-success-500');
    expect(series['Other calls'].values).to.deep.equal([5, 1]);
    expect(series['Other calls'].color).to.equal('--sl-color-primary-500');
  });

  it('draws only its own series under Errors and under Work', () => {
    const el = card(pulse([5], [1], [2]));
    el.filter = 'errors';
    expect(el.series.map((s) => s.name)).to.deep.equal(['Errors']);
    el.filter = 'work';
    expect(el.series.map((s) => s.name)).to.deep.equal(['Work']);
  });

  it('prints every call once: the three series add up to the total', async () => {
    const el = await fixture<FleetActivityCard>(
      html`<fleet-activity-card
        .pulse=${pulse([5, 1], [1, 0], [2, 3])}
        rangePhrase="this month"
      ></fleet-activity-card>`
    );
    const figures = el.shadowRoot!.querySelector(
      '[data-testid="fleet-figures"]'
    );
    expect(figures!.textContent!.replace(/\s+/g, ' ')).to.contain(
      '12 tool calls'
    );
    expect(figures!.textContent).to.contain('1 failed or refused');
    const chart = el.shadowRoot!.querySelector('pulse-histogram')!;
    expect(chart.series.map((s) => s.name)).to.deep.equal([
      'Errors',
      'Work',
      'Other calls',
    ]);
    expect(chart.starts).to.deep.equal([
      '2026-11-01T00:00:00Z',
      '2026-11-02T00:00:00Z',
    ]);
  });

  it('holds the chart height while the pulse is loading', async () => {
    const el = await fixture<FleetActivityCard>(
      html`<fleet-activity-card></fleet-activity-card>`
    );
    const skeleton = el.shadowRoot!.querySelector(
      '.chart-skeleton'
    ) as HTMLElement;
    expect(skeleton).to.exist;
    expect(skeleton.style.height).to.equal('var(--overview-chart-height)');
  });
});

describe('fleetHistoryHref', () => {
  const window = { since: SINCE, until: UNTIL };
  const params = (href: string) =>
    new URL(href, 'https://example.com').searchParams;

  it('opens Audit on every tool call of the exact window under All', () => {
    const query = params(fleetHistoryHref('all', window));
    expect(query.getAll('event_type')).to.deep.equal(['tool_call']);
    expect(query.get('since')).to.equal(SINCE);
    expect(query.get('until')).to.equal(UNTIL);
    expect(query.getAll('outcome')).to.deep.equal([]);
    expect(query.getAll('tool')).to.deep.equal([]);
  });

  it('asks for the error statuses the histogram counted under Errors', () => {
    const query = params(fleetHistoryHref('errors', window));
    expect(query.getAll('event_type')).to.deep.equal(['tool_call']);
    expect(query.getAll('outcome')).to.deep.equal([
      'failed',
      'upstream_error',
      'declined',
    ]);
    expect(query.get('outcome_match')).to.equal('any');
  });

  it('asks for the work tools that ran under Work', () => {
    const query = params(fleetHistoryHref('work', window));
    expect(query.getAll('outcome')).to.deep.equal(['executed']);
    expect(query.getAll('tool')).to.include('create_pull_request');
    expect(query.getAll('tool')).to.include('deposit_artifact');
  });

  it('builds the link from the lists the server counted with', () => {
    const query = params(
      fleetHistoryHref('errors', window, {
        ...FLEET_DEFINITION,
        error_statuses: ['failed', 'expired'],
      })
    );
    expect(query.getAll('outcome')).to.deep.equal(['failed', 'expired']);
  });
});

describe('matchesFeedFilter', () => {
  const tool = (extra: Partial<FeedEvent>): FeedEvent =>
    ({
      id: 'e1',
      at: '2026-11-01T00:00:00Z',
      text: '',
      kind: 'tool',
      tone: 'neutral',
      foldKey: 'tool:ran:agent:read_file',
      entity: 'read_file',
      ...extra,
    }) as FeedEvent;

  it('lists only tool calls, the rows the histogram counts', () => {
    expect(matchesFeedFilter(tool({}), 'all')).to.equal(true);
    for (const kind of ['session', 'other', 'gateway', 'execution'] as const) {
      expect(matchesFeedFilter(tool({ kind }), 'all')).to.equal(false);
    }
  });

  it('sorts failed and refused calls into Errors, work tools into Work', () => {
    const failed = tool({ tone: 'danger', foldKey: 'tool:failed:a:read_file' });
    const blocked = tool({ tone: 'warning', foldKey: 'tool:deny:a:read_file' });
    const work = tool({
      foldKey: 'tool:ran:a:create_issue',
      entity: 'create_issue',
    });
    expect(matchesFeedFilter(failed, 'errors')).to.equal(true);
    expect(matchesFeedFilter(blocked, 'errors')).to.equal(true);
    expect(
      matchesFeedFilter(tool({ foldKey: 'tool:expired:a:read_file' }), 'errors')
    ).to.equal(true);
    expect(matchesFeedFilter(work, 'errors')).to.equal(false);
    expect(matchesFeedFilter(work, 'work')).to.equal(true);
    expect(matchesFeedFilter(failed, 'work')).to.equal(false);
  });
});
