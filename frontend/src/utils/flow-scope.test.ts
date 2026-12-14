import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { FlowScope } from './flow-scope';

describe('FlowScope', () => {
  it('resumes one pending retry on visibility and removes the listener on stop', async () => {
    const sandbox = sinon.createSandbox();
    const clock = sandbox.useFakeTimers();
    let hidden = true;
    sandbox.stub(document, 'hidden').get(() => hidden);
    const remove = sandbox.spy(document, 'removeEventListener');
    const read = sandbox.stub().resolves([]);
    const scope = new FlowScope<string>(sinon.spy());
    try {
      await scope.load('tracker', read);
      await clock.tickAsync(12000);
      expect(read.callCount).to.equal(1);
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      document.dispatchEvent(new Event('visibilitychange'));
      expect(read.callCount).to.equal(2);
      hidden = true;
      await clock.tickAsync(5000);
      remove.resetHistory();
      scope.stop();
      expect(remove.calledWith('visibilitychange', sinon.match.func)).to.equal(
        true
      );
      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      expect(read.callCount).to.equal(2);
    } finally {
      scope.stop();
      sandbox.restore();
    }
  });

  it('coalesces repeated keys and stops after four backed-off retries', async () => {
    const clock = sinon.useFakeTimers();
    try {
      const publish = sinon.spy();
      const scope = new FlowScope<string>(publish);
      const read = sinon.stub().resolves([]);
      await scope.load('a', read);
      await scope.load('a', read);
      await clock.tickAsync(5999);
      expect(read.callCount).to.equal(2);
      await clock.tickAsync(60000);
      expect(read.callCount).to.equal(5);
      expect(publish.lastCall.args).to.deep.equal([[], 'empty']);
    } finally {
      clock.restore();
    }
  });
  it('ignores stale results and stops on failure or disconnect', async () => {
    const publish = sinon.spy();
    const scope = new FlowScope<string>(publish);
    let resolve!: (rows: string[]) => void;
    const slow = scope.load(
      'old',
      () =>
        new Promise((done) => {
          resolve = done;
        })
    );
    await scope.load('new', async () => ['new']);
    resolve(['old']);
    await slow;
    expect(publish.lastCall.args).to.deep.equal([['new'], 'ready']);
    await scope.load('error', async () => {
      throw new Error('offline');
    });
    expect(publish.lastCall.args).to.deep.equal([[], 'failed']);
    const pending = scope.load('last', async () => ['last']);
    scope.stop();
    await pending;
    expect(publish.lastCall.args).to.deep.equal([[], 'loading']);
  });
});
