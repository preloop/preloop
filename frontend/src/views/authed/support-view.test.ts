import { expect, fixture, html } from '@open-wc/testing';
import './support-view';
import { OPEN_SUPPORT_EVENT, type SupportView } from './support-view';

describe('support-view', () => {
  it('opens the assistant on arrival and from its primary action', async () => {
    let opened = 0;
    const count = () => opened++;
    window.addEventListener(OPEN_SUPPORT_EVENT, count);
    try {
      const el = await fixture<SupportView>(
        html`<support-view></support-view>`
      );
      expect(opened).to.equal(1);
      const buttons = el.shadowRoot!.querySelectorAll('sl-button');
      expect(buttons.length).to.equal(1);
      const primary = buttons[0];
      expect(primary.getAttribute('variant')).to.equal('primary');
      expect(primary.textContent!.trim()).to.equal('Ask Preloop support');
      primary.click();
      expect(opened).to.equal(2);
    } finally {
      window.removeEventListener(OPEN_SUPPORT_EVENT, count);
    }
  });
});
