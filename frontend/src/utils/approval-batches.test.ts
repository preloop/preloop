import { expect } from '@open-wc/testing';
import { approvalBatches } from './approval-batches';

function summary(items: unknown[]): string {
  return approvalBatches({ body: { currency: 'USD', items } })[0].summary.join(
    ' · '
  );
}

describe('approval batch amounts', () => {
  it('lists every distinct refund and the highest even after a long memo', () => {
    const values = [32, 45, 91, 120, 840, 180, 90, 4200];
    const line = summary(values.map((amount) => ({ amount })));
    expect(line)
      .to.include('8 items')
      .and.include('Total 5598 USD')
      .and.include('Highest 4200 USD');
    for (const amount of values)
      expect(line.split(' · ')).to.include(amount + ' USD');
  });

  for (const count of [30, 31]) {
    it(`counts unlisted distinct amounts for ${count} values`, () => {
      const items = Array.from({ length: count }, (_, i) => ({
        amount: i + 1,
      }));
      const line = summary([...items, { amount: 1 }]);
      expect(line).to.include(
        'Total ' + (1 + (count * (count + 1)) / 2) + ' USD'
      );
      expect(line)
        .to.include('Highest ' + count + ' USD')
        .and.include('2 × 1 USD');
      if (count === 30) {
        expect(line).not.to.include('not listed');
        for (let i = 2; i <= count; i++)
          expect(line.split(' · ')).to.include(i + ' USD');
      } else {
        expect(line)
          .to.include('Lowest 1 USD')
          .and.include('1 distinct amount not listed');
      }
    });
  }

  it('groups decimal strings numerically and sums without binary rounding', () => {
    expect(summary([{ amount: '0.10' }, { amount: 0.1 }, { amount: '0.20' }]))
      .to.include('2 × 0.10 USD')
      .and.include('Total 0.40 USD');
    expect(summary([{ amount: '-100.50' }, { amount: -5 }])).to.include(
      'Highest -5 USD'
    );
    expect(
      summary([{ amount: '9007199254740993.99' }, { amount: 0.01 }])
    ).to.include('Total 9007199254740994.00 USD');
  });

  it('keeps minor units explicit and never combines fields or currencies', () => {
    expect(summary([{ amount_minor: '120' }, { amount_minor: 45 }]))
      .to.include('amount_minor')
      .and.include('Total 165 USD')
      .and.not.include('1.65');
    for (const other of [
      { amount_minor: 45 },
      { price: 45 },
      { amount: 45, currency: 'EUR' },
      { amount: 45, unit: 'points' },
    ]) {
      expect(summary([{ amount: 45 }, other])).not.to.include('Total');
    }
    expect(summary([{ amount: 45 }, { amount: 45, currency: 'EUR' }]))
      .to.include('45 USD')
      .and.include('45 EUR')
      .and.not.include('2 ×');
  });

  it('does not combine different units under one currency', () => {
    const line = summary([
      { amount: 45, currency: 'USD', unit: 'cents' },
      { amount: 45, currency: 'USD', unit: 'dollars' },
    ]);
    expect(line)
      .to.include('cents')
      .and.include('dollars')
      .and.not.include('Total');
  });

  it('counts hidden and malformed amounts without implying a complete total', () => {
    expect(
      summary([
        { amount: 5 },
        { amount: '[REDACTED:number]' },
        {},
        { amount: '4x' },
      ])
    )
      .to.include('3 items have no readable amount')
      .and.include('5 USD')
      .and.not.include('Total');
    expect(summary([{ amount: 5, price: null }, { amount: 6 }]))
      .to.include('1 unreadable amount')
      .and.not.include('Total');
    expect(
      summary([
        { amount: 5, currency: '[REDACTED]' },
        { amount: 6, currency: '[REDACTED]' },
      ])
    ).not.to.include('Total');
  });
});
