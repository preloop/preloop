import { expect, fixture, html } from '@open-wc/testing';
import './delivery-card';
import { costLine, type DeliveryCard } from './delivery-card';
import type { OverviewPulse, PulseOutput } from '../overview-pulse-api';
import {
  canManageDelivery,
  isConfirmedEmptyDelivery,
} from '../views/authed/dashboard-control-plane-view';

const AT = new Date().toISOString();

function output(overrides: Partial<PulseOutput>): PulseOutput {
  return {
    kind: 'pull_request',
    subject: 'example-org/api#1',
    action: 'opened',
    at: AT,
    agent: 'Code reviewer',
    url: null,
    session_id: null,
    ...overrides,
  };
}

function pulse(delivery: Partial<OverviewPulse['delivery']>): OverviewPulse {
  return {
    since: AT,
    until: AT,
    granularity: 'day',
    buckets: [AT],
    activity: {
      activity: [1],
      errors: [0],
      activity_total: 1,
      errors_total: 0,
    },
    delivery: {
      total: 0,
      pull_requests: 0,
      merge_requests: 0,
      issues: 0,
      artifacts: 0,
      buckets: [0],
      items: [],
      truncated: false,
      ...delivery,
    },
    governance: { policy_blocks: 0, redactions: 0 },
  };
}

const WITH_OUTCOMES = pulse({
  total: 4,
  pull_requests: 1,
  buckets: [4],
  items: [
    output({}),
    output({
      kind: 'outcome',
      subject: 'TCK-1',
      action: 'reported',
      agent: 'Support agent',
      definition_id: 'def-tickets',
      self_reported: true,
    }),
    output({
      kind: 'outcome',
      subject: 'TCK-2',
      action: 'reported',
      agent: 'Support agent',
      definition_id: 'def-tickets',
    }),
    output({
      kind: 'outcome',
      subject: 'send_email',
      action: 'delivered',
      agent: 'Mail agent',
      definition_id: 'def-emails',
    }),
  ],
  outcomes: [
    {
      definition_id: 'def-tickets',
      name: 'Tickets',
      unit_label: 'tickets resolved',
      count: 2,
      value: null,
      cost: { per_outcome_usd: 0.25, attributed: 2, total: 2 },
    },
    {
      definition_id: 'def-emails',
      name: 'Emails',
      unit_label: 'emails sent',
      count: 1,
      value: null,
      cost: { per_outcome_usd: null, attributed: 0, total: 1 },
    },
    {
      definition_id: 'def-quiet',
      name: 'Quiet',
      unit_label: 'quiet things',
      count: 0,
      value: null,
      cost: { per_outcome_usd: null, attributed: 0, total: 0 },
    },
  ],
  kind_costs: {
    pull_request: { per_outcome_usd: 0.42, attributed: 1, total: 1 },
  },
  cost: { per_outcome_usd: 0.42, attributed: 3, total: 4 },
});

async function mount(data: OverviewPulse): Promise<DeliveryCard> {
  const el = await fixture<DeliveryCard>(
    html`<delivery-card .pulse=${data} rangePhrase="30d"></delivery-card>`
  );
  await el.updateComplete;
  return el;
}

function figures(el: DeliveryCard): HTMLButtonElement[] {
  return Array.from(
    el.shadowRoot!.querySelectorAll<HTMLButtonElement>(
      '[data-testid="delivery-counts"] button'
    )
  );
}

function rows(el: DeliveryCard): string[] {
  return Array.from(el.shadowRoot!.querySelectorAll('.output-row')).map((row) =>
    (row.textContent || '').replace(/\s+/g, ' ').trim()
  );
}

function cost(el: DeliveryCard): string {
  return (
    el.shadowRoot!.querySelector('[data-testid="delivery-cost"]')
      ?.textContent || ''
  )
    .replace(/\s+/g, ' ')
    .trim();
}

describe('delivery-card outcomes', () => {
  it('lists each outcome with outputs after the built-in kinds and filters by it', async () => {
    // AC 20. Protects the "<count> <unit_label>" figure and its filter;
    // rejects a zero-count outcome printed as "0 quiet things" and a click
    // that leaves other definitions' rows in the list.
    const el = await mount(WITH_OUTCOMES);
    expect(figures(el).map((b) => b.textContent!.trim())).to.deep.equal([
      '1 PR',
      '2 tickets resolved',
      '1 emails sent',
    ]);
    figures(el)[1].click();
    await el.updateComplete;
    expect(figures(el)[1].getAttribute('aria-pressed')).to.equal('true');
    expect(el.rows.map((row) => row.subject)).to.deep.equal(['TCK-1', 'TCK-2']);
    figures(el)[1].click();
    await el.updateComplete;
    expect(el.rows).to.have.length(4);
  });

  it('states the cost of the selection, or that it is unknown', async () => {
    // AC 21. Protects the cost line: a figure ending in "est." when known,
    // "Cost unknown" when no output has priced spend; rejects showing the
    // all-outputs figure for a selected outcome.
    const el = await mount(WITH_OUTCOMES);
    expect(cost(el)).to.equal('$0.42 est. per output · 3 of 4 attributed');
    figures(el)[2].click();
    await el.updateComplete;
    expect(cost(el)).to.equal('Cost unknown · 0 of 1 attributed');
    figures(el)[1].click();
    await el.updateComplete;
    expect(cost(el)).to.equal('$0.25 est. per output · 2 of 2 attributed');
    expect(cost(el).split(' per output')[0]).to.match(/est\.$/);
  });

  it('labels an outcome row by its definition and marks a self-report', async () => {
    // AC 22. Protects "<definition name> · <agent>" and the self-reported
    // label as plain meta text; rejects a chip (a label is not a state).
    const el = await mount(WITH_OUTCOMES);
    el.shadowRoot!.querySelector<HTMLButtonElement>('.detail-toggle')!.click();
    await el.updateComplete;
    const [, reported, verified] = rows(el);
    expect(reported).to.contain('Tickets · Support agent · self-reported');
    expect(verified).to.contain('Tickets · Support agent');
    expect(verified).not.to.contain('self-reported');
    expect(el.shadowRoot!.querySelector('.output-row sl-badge')).to.equal(null);
  });

  it('renders as before for a server that sends no outcomes or costs', async () => {
    // Protects the rollback guard (`?? []`): an older pulse body still
    // renders its built-in figures and no cost line.
    const el = await mount(
      pulse({ total: 1, pull_requests: 1, items: [output({})] })
    );
    expect(figures(el).map((b) => b.textContent!.trim())).to.deep.equal([
      '1 PR',
    ]);
    expect(cost(el)).to.equal('');
  });

  it('formats sub-cent costs to four decimals as DESIGN.md asks', () => {
    // Protects the money rule ("$0.0042", not "< $0.01" or "$0.00").
    expect(
      costLine({ per_outcome_usd: 0.0042, attributed: 1, total: 1 })
    ).to.equal('$0.0042 est. per output · 1 of 1 attributed');
  });

  it('offers Manage delivery beside the title only when given a destination', async () => {
    const without = await fixture<DeliveryCard>(
      html`<delivery-card
        .pulse=${pulse({ total: 0, buckets: [] })}
      ></delivery-card>`
    );
    expect(without.shadowRoot!.querySelector('a.range')).to.equal(null);
    const el = await fixture<DeliveryCard>(
      html`<delivery-card
        .pulse=${pulse({ total: 0, buckets: [] })}
        .manageHref=${'/console/delivery'}
      ></delivery-card>`
    );
    const link = el.shadowRoot!.querySelector('.card-head a.range')!;
    expect(link.textContent!.trim()).to.equal('Manage delivery');
    expect(link.getAttribute('href')).to.equal('/console/delivery');
  });

  it('treats only a confirmed, complete zero as empty', () => {
    expect(
      isConfirmedEmptyDelivery(pulse({ total: 0, buckets: [] }), false)
    ).to.equal(true);
    expect(isConfirmedEmptyDelivery(null, false)).to.equal(false);
    expect(
      isConfirmedEmptyDelivery(pulse({ total: 0, buckets: [] }), true)
    ).to.equal(false);
    expect(
      isConfirmedEmptyDelivery(
        pulse({ total: 0, buckets: [], truncated: true }),
        false
      )
    ).to.equal(false);
    expect(
      isConfirmedEmptyDelivery(pulse({ total: 3, buckets: [3] }), false)
    ).to.equal(false);
  });
});

it('requires account management access even for a flow editor', () => {
  const routes = ['delivery'];
  expect(canManageDelivery(undefined, routes)).to.equal(false);
  expect(canManageDelivery(null, [])).to.equal(false);
  expect(canManageDelivery(['view_flows'], routes)).to.equal(false);
  expect(canManageDelivery(['edit_flows'], routes)).to.equal(false);
  expect(canManageDelivery(['view_flows', 'edit_flows'], routes)).to.equal(
    false
  );
  expect(canManageDelivery(['manage_account'], routes)).to.equal(true);
  expect(canManageDelivery(null, routes)).to.equal(true);
});
