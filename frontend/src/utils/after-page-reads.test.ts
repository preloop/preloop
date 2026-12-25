import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  AFTER_PAGE_CAP_MS,
  AFTER_PAGE_LULL_MS,
  afterPageReads,
  requestStarted,
} from './after-page-reads';

describe('afterPageReads', () => {
  let clock: sinon.SinonFakeTimers;
  beforeEach(() => {
    clock = sinon.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  });
  afterEach(() => clock.restore());

  it('waits until the page has its answers', () => {
    const read = sinon.spy();
    const first = requestStarted();
    afterPageReads(read);
    clock.tick(AFTER_PAGE_LULL_MS * 3);
    expect(read).not.to.have.been.called;
    first();
    // The next step of the page starts at once and holds it back again.
    clock.tick(AFTER_PAGE_LULL_MS - 10);
    const second = requestStarted();
    clock.tick(AFTER_PAGE_LULL_MS);
    expect(read).not.to.have.been.called;
    second();
    clock.tick(AFTER_PAGE_LULL_MS);
    expect(read).to.have.been.calledOnce;
    clock.tick(AFTER_PAGE_CAP_MS);
    expect(read).to.have.been.calledOnce;
  });

  it('does not wait longer than the cap for a read that never ends', () => {
    const read = sinon.spy();
    const done = requestStarted();
    afterPageReads(read);
    clock.tick(AFTER_PAGE_CAP_MS - 1);
    expect(read).not.to.have.been.called;
    clock.tick(1);
    expect(read).to.have.been.calledOnce;
    done();
    clock.tick(AFTER_PAGE_CAP_MS);
    expect(read).to.have.been.calledOnce;
  });

  it('does not run once cancelled', () => {
    const read = sinon.spy();
    afterPageReads(read)();
    clock.tick(AFTER_PAGE_CAP_MS);
    expect(read).not.to.have.been.called;
  });

  it('counts one answer once', () => {
    const read = sinon.spy();
    const slow = requestStarted();
    const quick = requestStarted();
    afterPageReads(read);
    quick();
    quick();
    clock.tick(AFTER_PAGE_LULL_MS * 2);
    expect(read).not.to.have.been.called;
    slow();
    clock.tick(AFTER_PAGE_LULL_MS);
    expect(read).to.have.been.calledOnce;
  });
});
