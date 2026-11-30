import { expect } from '@open-wc/testing';

import { periodChangeShort, periodDeltaText } from './period-delta';

describe('period-delta', () => {
  it('says the change against the previous window in the Usage words', () => {
    expect(periodDeltaText(12, 10, 'this-month')).to.equal(
      '▲ 20% vs prior month'
    );
    expect(periodDeltaText(7, 10, 'last-30')).to.equal('▼ 30% vs prior 30d');
    expect(periodDeltaText(10, 10, 'this-week')).to.equal(
      'No change vs prior week'
    );
  });

  it('says nothing without a prior figure', () => {
    expect(periodDeltaText(5, 0, 'this-month')).to.equal(null);
    expect(periodChangeShort(5, 0)).to.equal(null);
    expect(periodChangeShort(0, 4)).to.equal('▼ 100%');
  });
});
