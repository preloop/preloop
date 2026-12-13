import { expect } from '@open-wc/testing';
import {
  draftThreshold,
  expressionFor,
  parseConditions,
} from './rule-page-draft';
import { schemaPaths } from './rule-words';

describe('the rule page argument builder', () => {
  const paths = schemaPaths({
    properties: {
      amount: { type: 'number', description: 'Refund amount in USD' },
      context: { type: 'object', properties: { region: { type: 'string' } } },
    },
  });

  it('drafts a grounded currency threshold into editable, typed rows', () => {
    const draft = draftThreshold(
      'Refunds over 50 dollars need approval',
      'issue_refund',
      paths,
      [],
      []
    );
    expect(draft?.action).to.equal('require_approval');
    expect(draft?.rows.map(expressionFor)).to.deep.equal(['args.amount > 50']);
    expect(parseConditions('args.amount > 50', paths)?.rows).to.deep.equal(
      draft?.rows
    );
    expect(
      draftThreshold(
        'Orders under 5 dollars are denied',
        'issue_refund',
        paths,
        [],
        []
      )
    ).to.be.null;
    expect(
      draftThreshold(
        'Refunds over 50 dollars need approval',
        'issue_refund',
        [],
        [],
        []
      )
    ).to.be.null;
  });

  it('converts an explicit USD minor-unit amount and preserves nested string literals', () => {
    const cents = schemaPaths({
      properties: {
        amount: { type: 'integer', description: 'Amount in USD cents' },
      },
    });
    const prompt = 'Refunds at least 3.75 dollars are denied';
    expect(
      draftThreshold(prompt, 'refund', cents, [], [])?.rows[0].value
    ).to.equal('375');
    const draft = draftThreshold(
      prompt,
      'refund',
      cents,
      [],
      [
        {
          tool: 'refund',
          argument: 'amount',
          minor_units: 100,
          units_label: 'cents',
        },
      ]
    );
    expect(draft?.rows.map(expressionFor)).to.deep.equal([
      'args.amount >= 375',
    ]);
    const value = 'North "A"';
    expect(
      expressionFor({
        field: 'context.region',
        operator: '==',
        type: 'string',
        value,
      })
    ).to.equal('args["context"]["region"] == ' + JSON.stringify(value));
  });
});

describe('reopening a saved argument condition', () => {
  it('round-trips JSON objects, nested fields and strings containing operators', () => {
    const rows = [
      {
        field: 'context',
        type: 'object',
        operator: '==',
        value: '{"region":"east","tags":["A && B"]}',
      },
      {
        field: 'context.region',
        type: 'string',
        operator: '!=',
        value: 'a "quoted" place',
      },
    ];
    expect(
      parseConditions(rows.map(expressionFor).join(' && '), [])?.rows
    ).to.deep.equal(rows);
    expect(parseConditions('args.a == 1 || args.b == 2 && args.c == 3', [])).to
      .be.null;
    expect(parseConditions('args.label.contains("unterminated)', [])).to.be
      .null;
  });
});
