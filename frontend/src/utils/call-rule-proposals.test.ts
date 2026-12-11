import { expect } from '@open-wc/testing';
import {
  fromWords,
  inferProposals,
  schemaExamples,
} from './call-rule-proposals';

describe('call rule proposals', () => {
  it('suggests a separating boundary first and reports wider alternatives', () => {
    const calls = [125, 80, 35, 8].map((amount) => ({ amount }));
    const choices = inferProposals(calls, new Set([0, 1]));
    expect(choices[0]).to.include({
      words: 'amount is over 35',
      matchedCalls: 2,
    });
    expect(
      choices.find((p) => p.words === 'amount is over 8')?.matchedCalls
    ).to.equal(3);
  });
  it('prefills a lone approval with a condition on its arguments', () => {
    const [choice] = inferProposals([{ category: 'example' }], new Set([0]));
    expect(choice.expression).to.include('== "example"');
  });
  it('counts an unchecked copy of the exact same arguments', () => {
    const calls = [{ meta: { a: 1, b: 2 } }, { meta: { b: 2, a: 1 } }];
    expect(
      inferProposals(calls, new Set([0])).map((choice) => choice.matchedCalls)
    ).not.to.include(1);
  });
  it('can separate a combination of two arguments', () => {
    const calls = [
      { state: 'open', kind: 'return' },
      { state: 'open', kind: 'sale' },
      { state: 'closed', kind: 'return' },
    ];
    const [choice] = inferProposals(calls, new Set([0]));
    expect(choice.matchedCalls).to.equal(1);
    expect(choice.expression).to.include('args["state"]');
    expect(choice.expression).to.include('args["kind"]');
  });
  it('uses the schema units and the declared spelling of the currency', () => {
    const fields = ['amount', 'currency'];
    const schema = {
      properties: {
        amount: { type: 'integer', description: 'US cents' },
        currency: { enum: ['usd', 'eur'] },
      },
    };
    const draft = fromWords(
      'refunds over 50 dollars need approval',
      'refund',
      fields,
      [],
      [],
      schema
    );
    expect(draft?.proposal.expression).to.include('> 5000');
    expect(draft?.proposal.expression).to.include('== "usd"');
    expect(draft?.action).to.equal('require_approval');
    expect(
      fromWords(
        'refunds over 50 dollars need approval',
        'refund',
        fields,
        [],
        [],
        null
      )
    ).to.be.undefined;
    expect(
      fromWords(
        'refunds over 50 except on Tuesdays',
        'refund',
        fields,
        [],
        [],
        schema
      )
    ).to.be.undefined;
  });
  it('prefers declared examples and deduplicates nested schema defaults', () => {
    expect(
      schemaExamples({
        properties: {
          payload: { properties: { mode: { enum: ['read', 'write'] } } },
        },
      })
    ).to.deep.equal([
      { payload: { mode: 'read' } },
      { payload: { mode: 'write' } },
    ]);
    expect(schemaExamples(null)).to.deep.equal([]);
  });
  it('keeps large strings out of the label and preserves the exact value', () => {
    const value = 'a'.repeat(3000);
    const [choice] = inferProposals([{ value }, { value: 'b' }], new Set([0]));
    expect(choice.words.length).to.be.lessThan(65);
    expect(choice.expression).to.contain(JSON.stringify(value));
  });
});
