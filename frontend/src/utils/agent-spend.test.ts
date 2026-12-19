import { expect } from '@open-wc/testing';
import {
  aggregateSpend,
  agentSpendOf,
  agentSpendSortValue,
  modelSpendOf,
  modelSpendWords,
  withholdAgentCost,
  withholdFlowCost,
} from './agent-spend';

describe('agent spend', () => {
  it('withholds every figure from a reader without view_cost', () => {
    expect(agentSpendOf({ estimated_cost: 0.42 }, false)).to.deep.equal({
      kind: 'withheld',
    });
    expect(agentSpendOf({ estimated_cost: 0 }, false).kind).to.equal(
      'withheld'
    );
    expect(
      agentSpendOf({ estimated_cost: 1, cost_withheld: true }, true).kind
    ).to.equal('withheld');
  });

  it('keeps a real zero and tells unpriced and partial from it', () => {
    expect(
      agentSpendOf({ estimated_cost: 0, cost_unpriced_requests: 0 }, true)
    ).to.deep.equal({ kind: 'amount', value: 0, unpriced: 0 });
    expect(
      agentSpendOf({ estimated_cost: null, cost_unpriced_requests: 2 }, true)
    ).to.deep.equal({ kind: 'unpriced', count: 2 });
    expect(
      agentSpendOf({ estimated_cost: 0.12, cost_unpriced_requests: 1 }, true)
    ).to.deep.equal({ kind: 'amount', value: 0.12, unpriced: 1 });
    expect(
      agentSpendOf({ estimated_cost: null, cost_unpriced_requests: null }, true)
    ).to.deep.equal({ kind: 'unpriced', count: null });
    expect(agentSpendOf({}, true)).to.deep.equal({ kind: 'unknown' });
  });

  it('keeps incomplete zero amounts and missing amounts out of priced totals', () => {
    for (const missing of [null, 2]) {
      expect(
        agentSpendOf(
          { estimated_cost: 0, cost_unpriced_requests: missing },
          true
        ).kind
      ).to.equal('unpriced');
      expect(
        aggregateSpend({ estimated_cost: 0, unpriced_requests: missing }).kind
      ).to.equal('unpriced');
    }
    expect(
      aggregateSpend({ estimated_cost: null, unpriced_requests: 0 }).kind
    ).to.equal('unknown');
    expect(
      agentSpendOf({ estimated_cost: 0.0001, cost_unpriced_requests: 1 }, true)
    ).to.deep.equal({ kind: 'amount', value: 0.0001, unpriced: 1 });
    expect(
      modelSpendOf(
        {
          estimated_cost: 0,
          subscription_request_count: 0,
          unpriced_request_count: null,
        },
        true,
        true
      ).kind
    ).to.equal('unknown');
  });

  it('ties hidden and unknown figures below every amount', () => {
    const hidden = agentSpendSortValue({ kind: 'withheld' });
    expect(hidden).to.equal(agentSpendSortValue({ kind: 'unknown' }));
    expect(hidden).to.be.below(
      agentSpendSortValue({ kind: 'amount', value: 0 })
    );
  });

  it('strips spend from agents and flow stats without touching the rest', () => {
    const agent = withholdAgentCost({
      id: 'a',
      total_requests: 3,
      estimated_cost: 0.42,
      cost_unpriced_requests: 1,
      subscription_usage: { api_equivalent_cost: 0.3 },
      subscription_usage_computed: true,
      monthly_spend: 2,
    });
    expect(agent).to.deep.equal({
      id: 'a',
      total_requests: 3,
      estimated_cost: null,
      cost_unpriced_requests: null,
      subscription_usage: null,
      subscription_usage_computed: false,
      cost_withheld: true,
    });
    expect(withholdAgentCost(agent)).to.equal(agent);
    const flow = withholdFlowCost({
      id: 'f',
      execution_stats: { total_execs: 2, estimated_cost: 0.77 },
    });
    expect(flow).to.deep.equal({
      id: 'f',
      execution_stats: { total_execs: 2 },
      cost_withheld: true,
    });
    expect(withholdFlowCost(flow)).to.equal(flow);
  });

  describe('per model', () => {
    const fmt = (v: number) => '$' + v.toFixed(2);
    const checked = {
      request_count: 3,
      unpriced_request_count: 0,
      zero_priced_request_count: 0,
      subscription_request_count: 0,
    };

    it('withholds any figure, zero included, from a reader who may not see it', () => {
      expect(
        modelSpendOf({ ...checked, estimated_cost: 4.2 }, false, true)
      ).to.deep.equal({ kind: 'withheld' });
      expect(
        modelSpendOf({ ...checked, estimated_cost: 0 }, false, true).kind
      ).to.equal('withheld');
      expect(modelSpendOf(null, false, true).kind).to.equal('withheld');
    });

    it('keeps a real zero apart from unpriced, subscription and no use', () => {
      expect(
        modelSpendOf(
          { ...checked, estimated_cost: 0, zero_priced_request_count: 3 },
          true,
          true
        )
      ).to.deep.include({ kind: 'amount', value: 0, unpriced: 0 });
      expect(
        modelSpendOf(
          { ...checked, estimated_cost: 0, unpriced_request_count: 3 },
          true,
          true
        ).kind
      ).to.equal('unpriced');
      expect(
        modelSpendOf(
          { ...checked, estimated_cost: 0, subscription_request_count: 3 },
          true,
          true
        ).kind
      ).to.equal('subscription');
      expect(modelSpendOf(null, true, true).kind).to.equal('none');
      expect(modelSpendOf(null, true, false).kind).to.equal('unknown');
    });

    it('keeps a mixed subscription and cancellation at its recorded amount', () => {
      const mixed = modelSpendOf(
        {
          ...checked,
          request_count: 2,
          estimated_cost: 0,
          subscription_request_count: 1,
        },
        true,
        true
      );
      expect(modelSpendWords(mixed, fmt, fmt)).to.include({
        text: '$0.00',
        note: 'plus 1 request on a subscription',
      });
    });

    it('never calls unchecked coverage unpriced or complete', () => {
      const zero = modelSpendOf({ estimated_cost: 0 }, true, true);
      expect(zero.kind).to.equal('unknown');
      expect(modelSpendWords(zero, fmt, fmt).text).to.not.equal('Unpriced');
      const some = modelSpendWords(
        modelSpendOf({ estimated_cost: 0.3 }, true, true),
        fmt,
        fmt
      );
      expect(some.text).to.equal('≥ $0.30');
      expect(some.note).to.equal('price coverage not checked');
    });

    it('keeps the qualifier visible, not only in the title', () => {
      const partial = modelSpendWords(
        modelSpendOf(
          { ...checked, estimated_cost: 0.1, unpriced_request_count: 1 },
          true,
          true
        ),
        fmt,
        fmt
      );
      expect(partial.text).to.equal('≥ $0.10');
      expect(partial.note).to.contain('1 request with no price');
    });
  });
});
