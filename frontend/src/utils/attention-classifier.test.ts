/**
 * Attention: one card per classifier that failed closed in the last hour
 * (#2760 §6).
 *
 * protects=the card title, link and count; fails_when=a classifier with no
 * blocks gets a card, the count or name is wrong, or the card links anywhere
 * but the Sensitive data tab; no_claim=the backend count (backend tests).
 */
import { expect } from '@open-wc/testing';

import { deriveAttentionItems } from './attention';
import {
  CLASSIFIER_STATUS_HREF,
  POLICY_BLOCKS_AUDIT_HREF,
  classifierUnavailableItems,
  policyBlockItems,
} from './attention-policy';

const entry = (name: string, blocked: number) => ({
  name,
  model: 'local-classifier',
  problem: blocked ? 'model_missing' : null,
  blocked_unavailable_last_hour: blocked,
});

describe('classifier unavailable attention items', () => {
  it('shows one card per classifier with blocks in the last hour', () => {
    const items = classifierUnavailableItems([
      entry('program_secrets', 12),
      entry('network_layouts', 0),
      entry('design_notes', 1),
    ]);
    expect(items.map((item) => item.title)).to.deep.equal([
      'Classifier program_secrets unavailable: 12 requests blocked in the last hour',
      'Classifier design_notes unavailable: 1 request blocked in the last hour',
    ]);
    const [first] = items;
    expect(first.kind).to.equal('policy');
    expect(first.href).to.equal(CLASSIFIER_STATUS_HREF);
    expect(CLASSIFIER_STATUS_HREF).to.equal(
      '/console/policies?tab=sensitive-data'
    );
    expect(first.detail).to.contain('model missing');
  });

  it('is part of the derived attention list', () => {
    const { items } = deriveAttentionItems({
      classifierStatus: [entry('program_secrets', 3)],
    });
    expect(items.map((item) => item.id)).to.include(
      'classifier:program_secrets'
    );
  });
});

describe('classifier block attention items', () => {
  const block = {
    rule_id: 'deny-secrets',
    rule_description: 'Block program secrets',
    target: 'model.request',
    classifier_name: 'program_secrets',
    category: 'program_name',
    agent_ref: 'managed_agent:eval-harness',
    count: 4,
    last_hit_id: 'hit-4',
    last_hit_at: '2026-01-02T03:04:05Z',
    last_latency_ms: 38,
    last_cache_hit: true,
    avg_latency_ms: 55,
  };

  it('shows count, rule, category, agent, last seen and verdict timing', () => {
    const [item] = policyBlockItems([block, { ...block, count: 0 }]);
    expect(item.title).to.equal(
      'Classifier program_secrets blocked eval-harness 4 times as program_name'
    );
    expect(item.detail).to.equal(
      'Rule deny-secrets denied model requests in the last 7 days. ' +
        'Last verdict 38 ms (cached). Mean verdict 55 ms.'
    );
    expect(item.at).to.equal(block.last_hit_at);
    expect(item.href).to.equal(CLASSIFIER_STATUS_HREF);
    expect(item.action?.href).to.equal(POLICY_BLOCKS_AUDIT_HREF);
    expect(item.fingerprint).to.equal('hit-4');
  });

  it('labels deterministic sensitive-data blocks', () => {
    const [item] = policyBlockItems([
      {
        ...block,
        classifier_name: null,
        category: null,
        last_latency_ms: null,
        avg_latency_ms: null,
        target: 'tool.result',
      },
    ]);
    expect(item.title).to.equal(
      'Sensitive data rule blocked eval-harness 4 times'
    );
    expect(item.detail).to.equal(
      'Rule deny-secrets denied tool results in the last 7 days'
    );
  });

  it('labels and links model I/O rules without a classifier', () => {
    const [item] = policyBlockItems([
      { ...block, classifier_name: null, category: null },
    ]);
    expect(item.title).to.equal('Model I/O rule blocked eval-harness 4 times');
    expect(item.href).to.equal('/console/policies');
  });

  it('is part of the derived attention list', () => {
    const { items } = deriveAttentionItems({ policyBlocks: [block] });
    expect(items.map((item) => item.id)).to.include(
      'policy-block:deny-secrets|model.request|program_name|managed_agent:eval-harness'
    );
  });
});
