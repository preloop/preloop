import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  investigationClock,
  investigationHref,
  InvestigationPosition,
  requestScope,
} from './cost-investigation';
import { ceilToMinute } from '../../utils/time-range';

describe('Cost investigation history', () => {
  let original: string;
  let state: unknown;
  const clock = new Date('2025-01-03T08:13:00.000Z');
  beforeEach(() => {
    original = location.href;
    state = history.state;
  });
  afterEach(() => {
    history.replaceState(state, '', original);
    sinon.restore();
  });

  it('only freezes valid past minute boundaries', () => {
    history.replaceState(null, '', '?as_of=' + clock.toISOString());
    expect(investigationClock().getTime()).to.equal(clock.getTime());
    for (const value of [
      'invalid',
      '2025-02-30T00:00:00.000Z',
      '2025-01-03T08:13:05.000Z',
      '1969-12-31T23:59:00.000Z',
      '9999-12-31T23:59:00.000Z',
    ]) {
      history.replaceState(null, '', '?as_of=' + value);
      const before = ceilToMinute().getTime();
      expect(investigationClock().getTime()).to.be.within(
        before,
        ceilToMinute().getTime()
      );
    }
  });

  it('only forwards the supported scope, tab and applicable window fields', () => {
    const account = '00000000-0000-0000-0000-000000000001';
    history.replaceState(
      null,
      '',
      '?q=sample&query=sample&agent=a&flow=f&model=m&provider=p&account_id=' +
        account
    );
    const scope = { ...requestScope(), query: 'sample', q: 'sample' };
    const period = {
      startDate: '2025-01-01T00:00:00.123456Z',
      endDate: clock.toISOString(),
    };
    const link = (exact: boolean) =>
      Object.fromEntries(
        new URL(
          investigationHref(
            'gateway',
            exact ? 'custom' : 'last-7',
            clock,
            exact ? period : null,
            scope,
            'models'
          ),
          location.origin
        ).searchParams
      );
    const common = {
      agent: 'a',
      flow: 'f',
      model: 'm',
      provider: 'p',
      tab: 'models',
    };
    expect(link(false)).to.deep.equal({
      ...common,
      range: 'last-7',
      as_of: clock.toISOString(),
    });
    expect(link(true)).to.deep.equal({
      ...common,
      range: 'custom',
      account_id: account,
      start_date: period.startDate,
      end_date: period.endDate,
    });
  });

  it('restores only the matching scroll port and releases observers on user input', async () => {
    const main = await fixture<HTMLElement>(
      html`<main class="main-content" style="height:100px;overflow:auto">
        <div style="height:500px"></div>
      </main>`
    );
    const host = main.firstElementChild as HTMLElement;
    const position = new InvestigationPosition(host);
    const disconnect = sinon.spy(ResizeObserver.prototype, 'disconnect');
    const remove = sinon.spy(window, 'removeEventListener');
    try {
      main.scrollTop = 230;
      position.save('last-7', clock, null);
      const saved = location.href;
      main.scrollTop = 0;
      history.replaceState(history.state, '', '?tab=issues');
      position.restore();
      expect(position['observer']).not.to.exist;
      history.replaceState(history.state, '', saved);
      position.restore();
      await waitUntil(() => main.scrollTop === 230);
      expect(disconnect.called).to.equal(true);
      host.style.height = '120px';
      position.restore();
      const last = position['observer'];
      window.dispatchEvent(new Event('wheel'));
      expect(disconnect.calledOn(last)).to.equal(true);
      for (const type of ['wheel', 'touchstart', 'keydown'])
        expect(remove.calledWith(type, position.stop)).to.equal(true);
    } finally {
      position.stop();
    }
  });
});
