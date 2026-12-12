import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { FlowScope } from './flow-scope';

describe('FlowScope', () => {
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
