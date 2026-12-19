import { expect, fixture } from '@open-wc/testing';
import { statusBadge } from './status-badge';

describe('Console status badges', () => {
  for (const tone of ['neutral', 'warning', 'danger', 'success'] as const) {
    it(`renders the ${tone} status as a labelled pill`, async () => {
      const badge = await fixture<HTMLElement>(statusBadge('Result', tone));
      expect(badge.getAttribute('variant')).to.equal(tone);
      expect(badge.hasAttribute('pill')).to.equal(true);
      expect(badge.textContent).to.equal('Result');
    });
  }
});
