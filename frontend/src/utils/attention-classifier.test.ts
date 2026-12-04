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
  classifierUnavailableItems,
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
