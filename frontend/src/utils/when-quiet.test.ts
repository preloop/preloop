import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { quiet, whenQuiet } from './when-quiet';

describe('whenQuiet', () => {
  let clock: sinon.SinonFakeTimers;
  let hidden: sinon.SinonStub;
  beforeEach(() => {
    clock = sinon.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    hidden = sinon.stub(document, 'hidden').value(false);
  });
  afterEach(() => {
    clock.restore();
    sinon.restore();
  });

  it('leaves the page time to ask first, then reads once', () => {
    const read = sinon.spy();
    whenQuiet(read);
    clock.tick(quiet.ms - 1);
    expect(read.called).to.be.false;
    clock.tick(1);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(read.calledOnce).to.be.true;
  });

  it('waits in a hidden tab until somebody looks at it', () => {
    hidden.value(true);
    const read = sinon.spy();
    whenQuiet(read);
    clock.tick(60_000);
    expect(read.called).to.be.false;
    hidden.value(false);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(read.calledOnce).to.be.true;
  });

  it('does not read after it was cancelled', () => {
    const read = sinon.spy();
    whenQuiet(read)();
    clock.tick(60_000);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(read.called).to.be.false;
  });
});
