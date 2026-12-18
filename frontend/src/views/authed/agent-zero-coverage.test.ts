import { expect } from '@open-wc/testing';
import { agentSpendOf, spendWords } from '../../utils/agent-spend';
import { formatUsd, formatUsdExact } from '../../utils/money';

describe('Agent price coverage', () => {
  const agent = {
    estimated_cost: 0,
    total_requests: 1,
    token_usage: { prompt_tokens: 9, completion_tokens: 2, total_tokens: 11 },
  };
  const words = (fields: Parameters<typeof agentSpendOf>[0]) =>
    spendWords(agentSpendOf(fields, true), formatUsd, formatUsdExact);

  it('explains a legacy zero without requiring hover', () => {
    for (const fields of [
      agent,
      { estimated_cost: 0, total_requests: 1 },
      { estimated_cost: 0, successful_requests: 1 },
      { estimated_cost: 0, failed_requests: 1 },
    ]) {
      expect(words(fields).text).to.include('$0.00');
      expect(words(fields).text).to.include('Coverage unknown');
    }
  });

  it('checks both token names and all cache counts independently', () => {
    const empty = { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };
    for (const usage of [
      { prompt_tokens: 1, input_tokens: 0 },
      { completion_tokens: 1, output_tokens: 0 },
      { input_tokens: 1 },
      { output_tokens: 1 },
      { total_tokens: 1 },
      { cache_read_tokens: 1 },
      { cache_write_tokens: 1 },
      { uncached_input_tokens: 1 },
    ]) {
      const row = { estimated_cost: 0, token_usage: { ...empty, ...usage } };
      expect(words(row).text).to.include('Coverage unknown');
      expect(words({ ...row, cost_unpriced_requests: 0 }).text).to.equal(
        '$0.00'
      );
    }
  });

  it('keeps measured zero, unpriced, partial and idle distinct', () => {
    expect(words({ ...agent, cost_unpriced_requests: 0 }).text).to.equal(
      '$0.00'
    );
    expect(
      words({ ...agent, estimated_cost: null, cost_unpriced_requests: 1 }).text
    ).to.equal('Unpriced');
    expect(
      words({ ...agent, estimated_cost: 1, cost_unpriced_requests: 1 }).text
    ).to.equal('≥ $1.00');
    expect(words({ estimated_cost: 0, total_requests: 0 }).text).to.equal(
      '$0.00'
    );
    expect(words({ estimated_cost: 0 }).text).to.equal('$0.00');
    expect(words({ estimated_cost: null }).text).to.equal('—');
  });

  it('respects a refusal even with a numeric reply', () => {
    expect(words({ ...agent, cost_withheld: true }).text).to.equal('—');
    expect(agentSpendOf(agent, false).kind).to.equal('withheld');
    expect(words({ ...agent, is_shared: true }).text).to.equal('—');
    expect(words({ ...agent, usage_computed: false }).text).to.equal('—');
  });
});
