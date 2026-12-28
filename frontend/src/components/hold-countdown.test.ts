import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';

import './hold-countdown';
import type { HoldCountdown } from './hold-countdown';

describe('hold-countdown', () => {
  let clock: sinon.SinonFakeTimers;
  beforeEach(() => {
    clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout', 'performance'],
    });
  });
  afterEach(() => clock.restore());

  it('counts the seconds down and says nothing about them to a screen reader', async () => {
    const el = await fixture<HoldCountdown>(
      html`<hold-countdown .until=${performance.now() + 5000}
        >Approving</hold-countdown
      >`
    );
    const seconds = () =>
      el.shadowRoot!.querySelector('.seconds')!.textContent!.trim();
    const seen = [seconds()];
    for (let i = 0; i < 5; i++) {
      clock.tick(1000);
      await el.updateComplete;
      seen.push(seconds());
    }
    expect(seen).to.deep.equal([
      'in 5s',
      'in 4s',
      'in 3s',
      'in 2s',
      'in 1s',
      'in 0s',
    ]);
    expect(el.textContent).to.equal('Approving');
    for (const part of el.shadowRoot!.querySelectorAll('.seconds, svg'))
      expect(part.getAttribute('aria-hidden')).to.equal('true');
    clock.tick(60_000);
    expect(clock.countTimers()).to.equal(0);
  });
});
