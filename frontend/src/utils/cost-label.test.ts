import { expect } from '@open-wc/testing';
import { agentCostFacts, costLabel, type CostFacts } from './cost-label';

const say = (facts: Partial<CostFacts>) => {
  const { kind, text, note } = costLabel({
    amount: 0,
    requests: 10,
    unpriced: 0,
    ...facts,
  });
  return [kind, text, note];
};
const use = (covered: number | null, value: number | null, requests = 10) => ({
  request_count: requests,
  covered_requests: covered,
  api_equivalent_cost: value,
});

describe('cost label', () => {
  it('names covered use and its list price instead of a zero', () => {
    const text = 'Covered by subscription';
    expect(say({ covered: use(10, 12.3) })).to.deep.equal([
      'covered',
      text,
      'about $12.30 at list price',
    ]);
    expect(say({ covered: use(4, 5) })[2]).to.equal(
      'at least $5.00 at list price'
    );
    expect(say({ covered: use(0, 0) })[2]).to.equal('no list price');
    // The server has not counted it yet: say nothing about the value.
    expect(say({ covered: use(null, null) })).to.deep.equal([
      'covered',
      text,
      '',
    ]);
    expect(say({ amount: null, covered: use(10, 1) })[1]).to.equal(text);
    // Other requests without a known sum: the total stays unknown.
    expect(say({ amount: null, covered: use(1, 1, 1) })[1]).to.equal('—');
  });

  it('says what is billed and what comes on top', () => {
    expect(say({ amount: 2 })).to.deep.equal(['billed', '$2.00 est.', '']);
    expect(say({ amount: 2, unpriced: 3 })[1]).to.equal('≥ $2.00 est.');
    expect(say({ amount: 2, unpriced: null })[1]).to.equal('≥ $2.00 est.');
    expect(say({ amount: 2, covered: use(4, 5, 4) })).to.deep.equal([
      'billed',
      '$2.00 est.',
      'plus subscription, about $5.00 at list price',
    ]);
  });

  it('does not call refused requests unpriced', () => {
    expect(say({ amount: null, requests: 3, failed: 3 })).to.deep.equal([
      'billed',
      'No cost',
      'every request failed',
    ]);
    expect(say({ amount: null, requests: 3, failed: 2 })[1]).to.equal('—');
    expect(
      say({ amount: null, requests: 3, failed: 2, unpriced: 1 })[1]
    ).to.equal('Unpriced');
  });

  it('never calls a missing price free, and keeps a real zero', () => {
    expect(say({ unpriced: 10 })[1]).to.equal('Unpriced');
    expect(say({ unpriced: null })[1]).to.equal('Unpriced');
    expect(say({ unpriced: 2, covered: use(8, 4, 8) })).to.deep.equal([
      'unpriced',
      'Unpriced',
      '2 requests, plus subscription, about $4.00 at list price',
    ]);
    expect(say({ amount: null })[1]).to.equal('—');
    expect(say({})[1]).to.equal('$0.00 est.');
  });

  it('does not call use covered while other requests are unchecked', () => {
    const covered = use(1, 1, 1);
    expect(say({ unpriced: null, covered })).to.deep.equal([
      'unpriced',
      'Unpriced',
      'plus subscription, about $1.00 at list price',
    ]);
    expect(
      say({ requests: 1, unpriced: null, amount: null, covered })[1]
    ).to.equal('Covered by subscription');
  });

  it('does not trust the zero of an older agent summary', () => {
    expect(
      costLabel(agentCostFacts({ estimated_cost: 0, total_requests: 5 })).text
    ).to.equal('Unpriced');
  });
});
