import { expect } from '@open-wc/testing';
import {
  agentSpendOf,
  agentSpendSortValue,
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
});
