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
    await clock.tickAsync(250);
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
});
