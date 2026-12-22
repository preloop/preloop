import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './browser-alerts';
import type { BrowserAlerts } from './browser-alerts';

describe('browser-alerts', () => {
  let ask: sinon.SinonStub;
  let permission: NotificationPermission;

  beforeEach(() => {
    localStorage.removeItem('preloop.browser_alerts.offer');
    permission = 'default';
    ask = sinon.stub().callsFake(async () => (permission = 'granted'));
    const fake = Object.defineProperty(
      { requestPermission: ask },
      'permission',
      { get: () => permission }
    );
    sinon.stub(window, 'Notification').value(fake);
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('preloop.browser_alerts.offer');
  });

  const mount = (offer: boolean) =>
    fixture<BrowserAlerts>(
      html`<browser-alerts ?offer=${offer}></browser-alerts>`
    );
  const button = (view: BrowserAlerts, name: string) =>
    view.shadowRoot!.querySelector<HTMLElement>(`[data-${name}]`);

  for (const offer of [false, true])
    it(`asks the browser only on a click (offer: ${offer})`, async () => {
      const view = await mount(offer);
      expect(ask.called).to.be.false;
      button(view, 'ask')!.click();
      expect(ask.calledOnce).to.be.true;
      await waitUntil(() => !button(view, 'ask'));
      const words = view.shadowRoot!.textContent!;
      if (offer) expect(words.trim()).to.equal('');
      else expect(words).to.contain('On in this browser');
    });

  it('offers once, and leaves the setting where it is', async () => {
    const view = await mount(true);
    button(view, 'later')!.click();
    await view.updateComplete;
    expect(button(view, 'ask')).to.equal(null);
    expect(button(await mount(true), 'ask')).to.equal(null);
    expect(button(await mount(false), 'ask')).to.exist;
    expect(ask.called).to.be.false;
  });

  it('says how to undo a refusal, which no button can', async () => {
    permission = 'denied';
    const view = await mount(false);
    expect(view.shadowRoot!.textContent).to.contain('Blocked in this browser');
    expect(button(view, 'ask')).to.equal(null);
    expect(button(await mount(true), 'ask')).to.equal(null);
  });
});
