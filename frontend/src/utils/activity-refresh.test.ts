import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { ActivityRefresh, isAgentActivity } from './activity-refresh';

describe('activity refreshes', () => {
  afterEach(() => sinon.restore());

  it('coalesces activity around long reads, explicit reads and scope changes', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    const finish = activity.begin();
    activity.request();
    await clock.tickAsync(31_000);
    expect(refresh.called).to.equal(false);
    finish();
    // A read that took 31 seconds is followed by as long a rest.
    await clock.tickAsync(30_999);
    expect(refresh.called).to.equal(false);
    await clock.tickAsync(1);
    expect(refresh.calledOnce).to.equal(true);
    activity.markRead();
    activity.request();
    await clock.tickAsync(29_999);
    activity.request();
    expect(refresh.calledOnce).to.equal(true);
    await clock.tickAsync(1);
    expect(refresh.calledTwice).to.equal(true);
    activity.request();
    activity.reset();
    await clock.tickAsync(31_000);
    expect(refresh.calledTwice).to.equal(true);
  });

  it('starts a new scope without the wait or the totals of the old one', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    const finish = activity.begin();
    expect(activity.totals(false)).to.equal(true);
    await clock.tickAsync(90_000);
    expect(activity.totals(false)).to.equal(true);
    finish();
    activity.reset();
    // The new list loads itself, then hears its first message.
    activity.markRead();
    expect(activity.totals(true)).to.equal(true);
    activity.request();
    await clock.tickAsync(29_999);
    expect(refresh.called).to.equal(false);
    await clock.tickAsync(1);
    expect(refresh.calledOnce).to.equal(true);
    // A read that the old scope still has open changes nothing here either.
    const late = activity.begin();
    await clock.tickAsync(60_000);
    activity.reset();
    late();
    activity.request();
    await clock.tickAsync(250);
    expect(refresh.calledTwice).to.equal(true);
  });

  it('keeps the rest after a slow read when the same list is read again', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    const finish = activity.begin();
    await clock.tickAsync(90_000);
    finish();
    // Both ways a page reads again: marked by hand, and a quick explicit read.
    activity.markRead();
    await activity.run(async () => {
      activity.markRead();
    });
    activity.request();
    await clock.tickAsync(89_999);
    expect(refresh.called).to.equal(false);
    await clock.tickAsync(1);
    expect(refresh.calledOnce).to.equal(true);
  });

  it('defers a scheduled refresh while hidden and unregisters a disposed scope', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    let hidden = false;
    sinon.stub(document, 'hidden').get(() => hidden);
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    activity.request();
    hidden = true;
    await clock.tickAsync(31_000);
    expect(refresh.called).to.equal(false);
    hidden = false;
    document.dispatchEvent(new Event('visibilitychange'));
    await clock.tickAsync(250);
    expect(refresh.calledOnce).to.equal(true);
    hidden = true;
    activity.request();
    activity.reset();
    hidden = false;
    document.dispatchEvent(new Event('visibilitychange'));
    await clock.tickAsync(31_000);
    expect(refresh.calledOnce).to.equal(true);
  });

  it('answers someone who waits sooner, and never faster than the read', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    activity.markRead();
    activity.request();
    activity.prompt();
    activity.prompt();
    await clock.tickAsync(4_999);
    expect(refresh.called).to.equal(false);
    await clock.tickAsync(1);
    expect(refresh.calledOnce).to.equal(true);
    const finish = activity.begin();
    activity.prompt();
    await clock.tickAsync(8_000);
    finish();
    await clock.tickAsync(7_999);
    expect(refresh.calledOnce).to.equal(true);
    await clock.tickAsync(1);
    expect(refresh.calledTwice).to.equal(true);
  });

  it('bounds a stream of messages, whatever the read costs', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    for (const [kind, cost, most] of [
      ['request', 3_000, 2],
      ['prompt', 0, 12],
      ['prompt', 3_000, 10],
      ['prompt', 20_000, 2],
    ] as const) {
      let reads = 0;
      let open = 0;
      const activity = new ActivityRefresh(() => {
        void activity.run(async () => {
          reads++;
          expect(++open).to.equal(1);
          await new Promise((resolve) => setTimeout(resolve, cost));
          open--;
        });
      });
      await activity.run(async () => {});
      for (let i = 0; i < 1_500; i++) {
        activity[kind]();
        await clock.tickAsync(200);
      }
      expect(reads / 5).to.be.at.most(most);
      expect(reads).to.be.at.least(5);
      activity.reset();
      await clock.tickAsync(60_000);
    }
  });

  it('keeps urgent news coming to a hidden tab, and catches up on return', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    let hidden = true;
    sinon.stub(document, 'hidden').get(() => hidden);
    const refresh = sinon.spy();
    const activity = new ActivityRefresh(refresh);
    activity.markRead();
    activity.prompt();
    await clock.tickAsync(29_999);
    expect(refresh.called).to.equal(false);
    await clock.tickAsync(1);
    expect(refresh.calledOnce).to.equal(true);
    activity.markRead();
    activity.prompt();
    await clock.tickAsync(6_000);
    hidden = false;
    document.dispatchEvent(new Event('visibilitychange'));
    await clock.tickAsync(250);
    expect(refresh.calledTwice).to.equal(true);
  });

  it('keeps lifecycle, control and owner changes on the fast path', () => {
    const payload = { agent_id: 'a', last_seen_at: 'now' };
    expect(
      isAgentActivity({ type: 'managed_agent_updated', payload })
    ).to.equal(true);
    expect(
      isAgentActivity({
        type: 'runtime_session_updated',
        payload: { last_request_at: 'now' },
      })
    ).to.equal(true);
    for (const type of [
      'managed_agent_suspended',
      'agent_control',
      'approval_requested',
      'runtime_session_ended',
    ])
      expect(isAgentActivity({ type, payload })).to.equal(false);
    expect(
      isAgentActivity({
        type: 'managed_agent_updated',
        payload: { ...payload, owner_user_id: null },
      })
    ).to.equal(false);
  });

  it('renews totals at most every 30 seconds and catches up later', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now() });
    try {
      const renewed: boolean[] = [];
      const activity: ActivityRefresh = new ActivityRefresh(() => {
        void activity.run(async () => {
          renewed.push(activity.totals(true));
        });
      });
      await activity.run(async () => {
        expect(activity.totals(false)).to.equal(true);
      });
      activity.prompt();
      await clock.tickAsync(6_000);
      expect(renewed).to.deep.equal([false]);
      // No further message arrives, yet the totals do not stay behind.
      await clock.tickAsync(31_000);
      expect(renewed).to.deep.equal([false, true]);
      await clock.tickAsync(120_000);
      expect(renewed).to.have.length(2);
      activity.reset();
    } finally {
      clock.restore();
    }
  });
});
