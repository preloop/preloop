import { expect } from '@open-wc/testing';
import {
  expressionFor,
  parseConditions,
  ruleReturnHref,
} from './rule-page-draft';
describe('the rule page argument builder', () => {
  it('preserves nested string literals', () => {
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
describe('pattern conditions', () => {
  it('anchors path globs and reopens them as editable regular expressions', () => {
    const expression = expressionFor({
      field: 'path',
      operator: 'glob',
      value: 'docs/**/*.md',
      type: 'string',
    });
    const row = parseConditions(expression, [])!.rows[0];
    expect(row.operator).to.equal('matches');
    const matches = new RegExp(row.value);
    expect(matches.test('docs/guide.md')).to.be.true;
    expect(matches.test('docs/files/guide.md')).to.be.true;
    expect(matches.test('otherdocs/guide.md')).to.be.false;
    expect(expressionFor(row)).to.equal(expression);
  });
  it('preserves escaped regular expressions and rejects invalid ones', () => {
    const row = {
      field: 'text',
      operator: 'matches',
      type: 'string',
      value: '"\\d+"',
    };
    expect(parseConditions(expressionFor(row), [])!.rows[0]).to.deep.equal(row);
    expect(() => expressionFor({ ...row, value: '(' })).to.throw('regex');
  });
});

describe('rule editor return links', () => {
  const href = (back: string) => ruleReturnHref(new URLSearchParams({ back }));
  it('returns to Fleet and filtered console lists', () => {
    for (const path of [
      '/console',
      '/console?view=activity#feed',
      '/console/policies?q=read',
    ])
      expect(href(path)).to.equal(path);
  });
  it('rejects external destinations and paths outside the console', () => {
    for (const path of [
      '//example.com',
      'https://example.com/console',
      '/console/../admin',
      '/console-extra',
    ])
      expect(href(path)).to.equal('/console/tools');
  });
});
