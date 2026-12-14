import { expect } from '@open-wc/testing';
import type { Tool } from '../components/tool-card';
import {
  initialDraft,
  toolKey,
  classSelection,
  sharedPaths,
  expressionForDraft,
} from './rule-journey';

const tool = (id: string, type = 'integer'): Tool => ({
  name: 'issue_refund',
  source: 'mcp',
  source_id: id,
  source_name: id,
  schema: { properties: { amount: { type }, currency: { type: 'string' } } },
  is_enabled: true,
  approval_workflow_id: null,
  config_id: null,
  description: '',
  has_approval_condition: false,
});

describe('Rule journey', () => {
  it('keeps same-name tools distinct and checks types again after scope changes', () => {
    const a = tool('first'),
      b = tool('second', 'string');
    const draft = initialDraft(a);
    draft.mode = 'conditions';
    draft.rows = [
      { field: 'amount', operator: '>', value: '50', type: 'integer' },
    ];
    expect(toolKey(a)).not.to.equal(toolKey(b));
    expect(sharedPaths([a, b]).map((p) => p.path)).to.deep.equal(['currency']);
    expect(() => expressionForDraft(draft, [a, b])).to.throw('shared');
    expect(expressionForDraft(draft, [a])).to.equal('args.amount > 50');
  });
  it('keeps unknown writes for review and excludes declared reads and other servers', () => {
    const unknown = tool('one'),
      write = { ...tool('one'), read_only_hint: false };
    expect(
      classSelection(
        [unknown, write, { ...tool('one'), read_only_hint: true }, tool('two')],
        'one'
      )
    ).to.deep.equal([unknown, write]);
  });
  it('keeps the entire value for exact matches without copying a recorded payload into the draft', () => {
    const t = tool('first'),
      draft = initialDraft(t);
    const memo = 'x'.repeat(3000);
    const call = {
      arguments: { 'invoice.region': { tags: ['A && B'] }, memo },
    };
    draft.mode = 'call';
    draft.fields = ['invoice.region', 'memo'];
    expect(expressionForDraft(draft, [t], call)).to.equal(
      'args["invoice.region"] == {"tags":["A && B"]} && args["memo"] == "' +
        memo +
        '"'
    );
    expect(JSON.stringify(draft)).not.to.include(memo);
    expect(() => expressionForDraft(draft, [t])).to.throw('past call');
    draft.fields = [];
    expect(() => expressionForDraft(draft, [t], call)).to.throw('at least one');
  });
  it('requires a new proposal after changing tools and preserves it when returning', () => {
    const t = tool('first'),
      draft = initialDraft(t);
    draft.mode = 'words';
    draft.proposed = 'args.amount > 50';
    draft.proposalScope = JSON.stringify(draft.keys);
    draft.keys.push(toolKey(tool('second')));
    expect(() => expressionForDraft(draft, [t])).to.throw('scope');
    draft.keys.pop();
    expect(expressionForDraft(draft, [t])).to.equal('args.amount > 50');
  });
});
