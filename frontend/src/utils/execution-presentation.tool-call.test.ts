import { expect } from '@open-wc/testing';

import { approvalStatusVariant } from './approvals';
import { toolCallStatusVariant } from './execution-presentation';

describe('toolCallStatusVariant (#2814)', () => {
  it('shows a call held for approval with the shared pending treatment', () => {
    expect(toolCallStatusVariant('pending_approval')).to.equal('neutral');
    expect(toolCallStatusVariant('parked_for_human')).to.equal('neutral');
    expect(toolCallStatusVariant('pending_approval')).to.equal(
      approvalStatusVariant('pending')
    );
  });

  it('keeps green for a call that ran and red for one that did not', () => {
    expect(toolCallStatusVariant('success')).to.equal('success');
    expect(toolCallStatusVariant('error')).to.equal('danger');
    expect(toolCallStatusVariant('refused')).to.equal('danger');
  });

  it('keeps a call that is in flight or only detected neutral', () => {
    expect(toolCallStatusVariant('pending')).to.equal('neutral');
    expect(toolCallStatusVariant('detected')).to.equal('neutral');
    expect(toolCallStatusVariant('something_new')).to.equal('neutral');
    expect(toolCallStatusVariant(undefined)).to.equal('neutral');
  });
});
