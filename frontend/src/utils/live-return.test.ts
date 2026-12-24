import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import {
  livePaused,
  onLivePaused,
  onLiveReturn,
  resetLiveReturnForTest,
  returnTiming,
} from './live-return';

const { settle, spread, floor, away, notice } = returnTiming;
const set = (state: ConnectionState): void =>
  (
    unifiedWebSocketManager as unknown as {
      setState(state: ConnectionState): void;
    }
  ).setState(state);
const drop = () => set(ConnectionState.RECONNECTING);
const connect = () => set(ConnectionState.CONNECTED);

describe('reading again after live updates were away', () => {
  let clock: sinon.SinonFakeTimers;
  let hidden: boolean;
  let read: sinon.SinonSpy;
  let stop: () => void;

  const show = (value: boolean): void => {
    hidden = !value;
    document.dispatchEvent(new Event('visibilitychange'));
  };

  beforeEach(() => {
    hidden = false;
    sinon.stub(document, 'hidden').get(() => hidden);
    connect();
    clock = sinon.useFakeTimers({ now: Date.now(), shouldAdvanceTime: false });
    resetLiveReturnForTest();
    read = sinon.spy();
    stop = onLiveReturn(read);
  });
  afterEach(() => {
    stop();
    set(ConnectionState.DISCONNECTED);
    resetLiveReturnForTest();
    clock.restore();
    sinon.restore();
  });

  it('reads once after a drop, not before the connection has settled', () => {
    drop();
    clock.tick(4_000);
    expect(read.callCount).to.equal(0);
    connect();
    clock.tick(settle - 1);
    expect(read.callCount).to.equal(0);
    clock.tick(spread + 1);
    expect(read.callCount).to.equal(1);
    clock.tick(60_000);
    expect(read.callCount).to.equal(1);
  });

  it('spreads the reads of many consoles over the whole time', () => {
    const random = sinon.stub(Math, 'random');
    for (const [value, at] of [
      [0, settle],
      [1, settle + spread],
    ] as const) {
      random.returns(value);
      resetLiveReturnForTest();
      read.resetHistory();
      drop();
      connect();
      clock.tick(at - 1);
      expect(read.callCount).to.equal(0);
      clock.tick(1);
      expect(read.callCount).to.equal(1);
    }
  });

  it('causes no storm when the connection keeps dropping', () => {
    for (let i = 0; i < 60; i++) {
      drop();
      clock.tick(500);
      connect();
      clock.tick(500);
    }
    // A minute of flapping: at most one round for every floor.
    expect(read.callCount).to.be.at.most(60_000 / floor);
    const before = read.callCount;
    clock.tick(floor + settle + spread);
    expect(read.callCount - before).to.equal(1);
  });

  it('leaves the first connection and a sign-out alone', () => {
    set(ConnectionState.DISCONNECTED);
    clock.tick(60_000);
    set(ConnectionState.CONNECTING);
    connect();
    clock.tick(60_000);
    expect(read.callCount).to.equal(0);
    expect(livePaused()).to.equal(false);
  });

  it('skips a page that opened after the connection was back', () => {
    drop();
    clock.tick(1_000);
    connect();
    clock.tick(100);
    const late = sinon.spy();
    const release = onLiveReturn(late);
    clock.tick(settle + spread);
    release();
    expect(read.callCount).to.equal(1);
    expect(late.callCount).to.equal(0);
  });

  it('waits for a hidden tab to be opened', () => {
    show(false);
    drop();
    clock.tick(2_000);
    connect();
    clock.tick(10_000);
    expect(read.callCount).to.equal(0);
    show(true);
    clock.tick(1);
    expect(read.callCount).to.equal(1);
  });

  it('reads on return to a tab left for long, not after a glance away', () => {
    show(false);
    clock.tick(away - 1);
    show(true);
    clock.tick(5_000);
    expect(read.callCount).to.equal(0);
    show(false);
    clock.tick(away);
    show(true);
    clock.tick(1);
    expect(read.callCount).to.equal(1);
  });

  it('reads when a page that loaded in a background tab is opened later', () => {
    hidden = true;
    resetLiveReturnForTest();
    clock.tick(away);
    show(true);
    clock.tick(1);
    expect(read.callCount).to.equal(1);
  });

  it('reads when a tab that started hidden is opened after a while', () => {
    stop();
    hidden = true;
    resetLiveReturnForTest();
    read = sinon.spy();
    stop = onLiveReturn(read);
    clock.tick(away - 1);
    show(true);
    clock.tick(1);
    expect(read.callCount, 'opened too soon').to.equal(0);
    show(false);
    clock.tick(away);
    show(true);
    clock.tick(1);
    expect(read.callCount).to.equal(1);
  });

  it('says so after a few seconds and stops when the connection is back', () => {
    const changed = sinon.spy();
    const release = onLivePaused(changed);
    drop();
    clock.tick(notice - 1);
    connect();
    clock.tick(notice);
    expect(changed.callCount, 'a short drop').to.equal(0);
    drop();
    // Every retry passes through "connecting": the wait does not start over.
    set(ConnectionState.CONNECTING);
    clock.tick(notice / 2);
    drop();
    clock.tick(notice / 2);
    expect(livePaused()).to.equal(true);
    connect();
    expect(livePaused()).to.equal(false);
    expect(changed.callCount).to.equal(2);
    release();
  });

  it('keeps reading the other pages when one fails', () => {
    sinon.stub(console, 'error');
    stop();
    stop = onLiveReturn(() => {
      throw new Error('x');
    });
    const release = onLiveReturn(read);
    drop();
    connect();
    clock.tick(settle + spread);
    release();
    expect(read.callCount).to.equal(1);
  });
});
