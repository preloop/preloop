import { expect, fixture, html } from '@open-wc/testing';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../test-helpers/live-gap';
import { returnTiming } from '../utils/live-return';
import './live-notice';
import type { LiveNotice } from './live-notice';

describe('live-notice', () => {
  const { notice } = returnTiming;
  beforeEach(() => {
    startLive();
    returnTiming.notice = 10;
  });
  afterEach(() => {
    returnTiming.notice = notice;
    endLive();
  });

  it('speaks only while live updates are away', async () => {
    const el = await fixture<LiveNotice>(html`<live-notice></live-notice>`);
    const status = el.shadowRoot!.querySelector('[role=status]')!;
    expect(status.textContent!.trim()).to.equal('');
    dropLive();
    await new Promise((resolve) => setTimeout(resolve, 30));
    await el.updateComplete;
    expect(status.textContent!.trim()).to.equal(
      'Live updates paused. Reconnecting.'
    );
    // On a phone the icon is all there is, and nothing can be fetched now.
    const icon = status.querySelector('svg')!;
    expect(icon.getBoundingClientRect().width).to.be.greaterThan(8);
    expect(status.querySelector('sl-icon')).not.to.exist;
    returnLive();
    await el.updateComplete;
    expect(status.textContent!.trim()).to.equal('');
    expect(status.isConnected).to.equal(true);
  });
});
