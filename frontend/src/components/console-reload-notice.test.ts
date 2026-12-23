import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import {
  RELEASE_CHECK_MS,
  RELEASE_CONFIRM_MS,
  type ConsoleReloadNotice,
} from './console-reload-notice';
import './console-reload-notice';

describe('console-reload-notice', () => {
  let clock: sinon.SinonFakeTimers;
  let current: string | undefined;
  let check: sinon.SinonStub;
  let reload: sinon.SinonSpy;

  beforeEach(() => {
    current = 'old';
    check = sinon.stub().callsFake(async () => current);
    reload = sinon.spy();
  });
  afterEach(() => {
    clock.restore();
    sinon.restore();
  });

  async function mount(
    loaded: string | undefined = 'old'
  ): Promise<ConsoleReloadNotice> {
    clock = sinon.useFakeTimers({
      now: Date.now(),
      toFake: ['setTimeout', 'clearTimeout', 'Date'],
    });
    return fixture(
      html`<console-reload-notice
        .loaded=${loaded}
        .check=${check}
        .reload=${reload}
      ></console-reload-notice>`
    );
  }
  async function pass(ms: number, el: ConsoleReloadNotice): Promise<void> {
    await clock.tickAsync(ms);
    await el.updateComplete;
  }
  const notice = (el: ConsoleReloadNotice): Element | null =>
    el.shadowRoot!.querySelector('.notice');

  it('offers a reload once two answers agree, and never reloads by itself', async () => {
    const el = await mount();
    await pass(RELEASE_CHECK_MS, el);
    expect(notice(el)).to.not.exist;
    current = 'new';
    await pass(RELEASE_CHECK_MS, el);
    expect(notice(el)).to.not.exist;
    await pass(RELEASE_CONFIRM_MS, el);
    expect(notice(el)?.textContent).to.contain('newer version of the console');
    await pass(24 * 60 * 60_000, el);
    expect(reload.called).to.be.false;
    el.shadowRoot!.querySelector('sl-button')!.click();
    expect(reload.calledOnce).to.be.true;
  });

  it('stays quiet when a rollout answers with the old release again', async () => {
    const el = await mount();
    current = 'new';
    await pass(RELEASE_CHECK_MS, el);
    current = 'old';
    await pass(RELEASE_CONFIRM_MS, el);
    expect(notice(el)).to.not.exist;
  });

  it('says nothing when the check fails', async () => {
    const el = await mount();
    check.rejects(new Error('offline'));
    await pass(RELEASE_CHECK_MS * 3, el);
    expect(check.callCount).to.equal(3);
    expect(notice(el)).to.not.exist;
  });

  it('stays dismissed for that release and announces the next', async () => {
    const el = await mount();
    current = 'new';
    await pass(RELEASE_CHECK_MS + RELEASE_CONFIRM_MS, el);
    (el.shadowRoot!.querySelector('sl-icon-button') as HTMLElement).click();
    await pass(RELEASE_CHECK_MS, el);
    expect(notice(el)).to.not.exist;
    current = 'newer';
    await pass(RELEASE_CHECK_MS + RELEASE_CONFIRM_MS, el);
    expect(notice(el)).to.exist;
  });

  it('asks nothing in a development build or after it is removed', async () => {
    const el = await mount('');
    await pass(RELEASE_CHECK_MS * 2, el);
    el.loaded = 'old';
    el.remove();
    await pass(RELEASE_CHECK_MS * 2, el);
    expect(check.called).to.be.false;
  });
});
