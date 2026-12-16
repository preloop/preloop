import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from './console-read-cache';
import { warmOnIntent } from './console-intent';
import { ConsoleWrites } from './console-optimistic-write';

describe('Console intent and writes', () => {
  let cache: ConsoleReadCache;
  beforeEach(() => {
    cache = new ConsoleReadCache({
      person: 'a',
      effectivePerson: 'b',
      scope: 'own',
      account: 'team',
      accessRevision: '1',
    });
  });
  afterEach(() => cache.dispose());

  it('only imports and reads authorized summaries, coalescing focus and hover without forwarding link arguments', async () => {
    let allowed = false;
    const load = sinon.stub().resolves();
    const summary = sinon.stub().resolves({ id: '1' });
    const query = { resource: 'flow.1' };
    const warm = warmOnIntent({
      cache,
      allowed: () => allowed,
      query,
      load,
      summary,
    });
    const link = await fixture<HTMLAnchorElement>(
      html`<a
        href="/console/flows/1?argument=private#fragment"
        @focus=${warm}
        @pointerenter=${warm}
        >Open</a
      >`
    );
    link.dispatchEvent(new PointerEvent('pointerenter'));
    expect(load.called || summary.called).to.be.false;
    allowed = true;
    link.focus();
    link.dispatchEvent(new PointerEvent('pointerenter'));
    await waitUntil(() => !!cache.peek(query));
    expect(load.args).to.deep.equal([[]]);
    expect(summary.args).to.have.length(1);
    expect(summary.firstCall.args).to.have.length(1);
    expect(summary.firstCall.args[0]).to.be.instanceOf(AbortSignal);
    cache.dispose();
    warm();
    expect(summary.calledOnce).to.be.true;
  });

  it('blocks duplicate sends, rolls back the row, order, count and focus on refusal', async () => {
    const writes = new ConsoleWrites(cache);
    const button = await fixture<HTMLButtonElement>(
      html`<button>Pause</button>`
    );
    const old = { rows: ['a', 'b'], count: 2 };
    let state = old;
    const send = sinon.stub().rejects({ status: 422 });
    const refused = sinon.spy();
    const write = {
      key: 'a',
      invalidate: ['flows', 'home'],
      pending: () => {
        state = { rows: ['b'], count: 1 };
        return () => {
          state = old;
        };
      },
      send,
      commit: sinon.spy(),
      verify: sinon.stub(),
      refused,
      focus: () => button.focus(),
    };
    const result = writes.run(write);
    expect(writes.busy('a')).to.be.true;
    expect(state.count).to.equal(1);
    await writes.run(write);
    await result;
    expect(state).to.equal(old);
    expect(document.activeElement).to.equal(button);
    expect(send.calledOnce && refused.calledOnce).to.be.true;
    expect(write.verify.called || write.commit.called).to.be.false;
  });

  it('re-reads conflicts and keeps unknown decisions locked while offline', async () => {
    const writes = new ConsoleWrites(cache);
    const write = {
      key: '1',
      invalidate: ['rows', 'home'],
      pending: () => () => {},
      send: sinon.stub().rejects({ status: 412 }),
      verify: sinon.stub().onFirstCall().resolves('winner').rejects(),
      commit: sinon.spy(),
      refused: sinon.spy(),
    };
    await cache.read({ resource: 'home' }, async () => 1).refresh;
    await writes.run(write);
    expect(write.commit.calledOnceWithExactly('winner')).to.be.true;
    expect(cache.peek({ resource: 'home' })).to.equal(undefined);
    write.send.rejects(new TypeError('offline'));
    await writes.run(write);
    expect(writes.busy('1')).to.be.true;
    await writes.run(write);
    expect(write.send.calledTwice).to.be.true;
    writes.verified('1');
    expect(writes.busy('1')).to.be.false;
  });
});
