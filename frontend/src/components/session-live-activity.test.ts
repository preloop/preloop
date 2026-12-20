import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import './session-live-activity';
import type { SessionLiveActivity } from './session-live-activity';
import type { LiveSessionState } from '../utils/live-session';
import { deriveLiveSessionState } from '../utils/live-session';

const SINCE = Date.parse('2026-10-02T09:00:00Z');

function state(overrides: Partial<LiveSessionState> = {}): LiveSessionState {
  return {
    status: 'model_processing',
    label: 'Model processing',
    detail: 'openai/gpt-5',
    since: SINCE,
    transport: 'connected',
    lastUpdateAt: SINCE,
    pendingApprovalCount: 0,
    ...overrides,
  };
}

function labelText(el: SessionLiveActivity): string {
  return (
    el
      .shadowRoot!.querySelector('[data-testid="live-activity-label"]')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim() ?? ''
  );
}

async function renderLine(
  value: LiveSessionState,
  now = SINCE + 12_000
): Promise<SessionLiveActivity> {
  const el = await fixture<SessionLiveActivity>(
    html`<session-live-activity
      .state=${value}
      .now=${now}
    ></session-live-activity>`
  );
  await el.updateComplete;
  return el;
}

describe('session-live-activity', () => {
  it('shows the status and turn elapsed time in one line', async () => {
    const el = await renderLine(state());

    const line = el.shadowRoot!.querySelector('[data-testid="live-activity"]')!;
    expect(line.getAttribute('data-status')).to.equal('model_processing');
    expect(line.getAttribute('data-phase')).to.equal('thinking');
    expect(labelText(el)).to.equal('Working (12s)');
    expect(line.querySelector('agent-status-line')).to.not.equal(null);
  });

  it("speaks the runtime's words for a Claude Code turn", async () => {
    const el = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .state=${state()}
        .now=${SINCE + 12_000}
        .turn=${{
          sourceType: 'claude_code',
          turnState: 'working',
          turnStartedAt: '2026-10-02T09:00:00',
        }}
      ></session-live-activity>`
    );
    expect(labelText(el)).to.match(/^\S+… \(12s · thinking\)$/);
  });

  it('shows the turn footer once the turn ended', async () => {
    const el = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .state=${state({ status: 'idle', label: 'Idle', since: null })}
        .now=${SINCE + 600_000}
        .turn=${{
          sourceType: 'codex',
          turnState: 'your_turn',
          turnStartedAt: '2026-10-02T09:00:00',
          turnEndedAt: '2026-10-02T09:03:24',
        }}
      ></session-live-activity>`
    );
    const footer = el.shadowRoot!.querySelector('[data-testid="turn-footer"]');
    expect(footer?.textContent).to.match(/^Worked for 3m 24s • /);
  });

  it('announces a turn end that arrives while the host still says idle', async () => {
    const idle = state({ status: 'idle', label: 'Idle', since: null });
    const el = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .state=${idle}
        .now=${SINCE + 600_000}
        .turn=${{
          sourceType: 'codex',
          turnState: 'working',
          turnStartedAt: '2026-10-02T09:00:00',
        }}
      ></session-live-activity>`
    );
    el.turn = {
      sourceType: 'codex',
      turnState: 'your_turn',
      turnStartedAt: '2026-10-02T09:00:00',
      turnEndedAt: '2026-10-02T09:03:24',
    };
    await el.updateComplete;
    await el.updateComplete;
    const live = el.shadowRoot!.querySelector('.live-region')!;
    expect(live.textContent).to.contain('Worked for 3m 24s');
  });

  it('keeps the elapsed readout anchored to when the status began', async () => {
    const first = await renderLine(state(), SINCE + 12_000);
    expect(labelText(first)).to.equal('Working (12s)');

    // A re-render at a later clock must advance the same status, never restart it.
    first.now = SINCE + 45_000;
    await first.updateComplete;
    expect(labelText(first)).to.equal('Working (45s)');
  });

  it('shows the pending count and offers an in-place jump', async () => {
    const el = await renderLine(
      state({
        status: 'waiting_for_approval',
        label: 'Waiting for approval',
        detail: '2 pending',
        pendingApprovalCount: 2,
      })
    );

    const jump = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-testid="live-activity-jump"]'
    )!;
    expect(jump).to.not.equal(null);

    let detail: unknown = null;
    el.addEventListener('live-activity-pending-jump', (event) => {
      detail = (event as CustomEvent).detail;
    });
    jump.click();

    expect(detail).to.deep.equal({ count: 2 });
  });

  it('offers no jump when nothing is pending', async () => {
    const el = await renderLine(state());

    expect(
      el.shadowRoot!.querySelector('[data-testid="live-activity-jump"]')
    ).to.equal(null);
  });

  it('reports a dropped socket separately from the work status', async () => {
    const el = await renderLine(
      state({ status: 'idle', label: 'Idle', transport: 'reconnecting' })
    );

    const line = el.shadowRoot!.querySelector('[data-testid="live-activity"]')!;
    expect(line.getAttribute('data-status')).to.equal('idle');
    expect(line.getAttribute('data-transport')).to.equal('reconnecting');
    expect(
      line.querySelector('[data-testid="live-activity-transport"]')?.textContent
    ).to.contain('Reconnecting');
  });

  it('announces a state change once, not every elapsed second', async () => {
    const el = await renderLine(state());
    const live = el.shadowRoot!.querySelector('[aria-live="polite"]')!;
    expect(live.textContent).to.contain('Working, 12s elapsed');

    el.now = SINCE + 30_000;
    await el.updateComplete;
    // The announcement does not follow the ticking number.
    expect(
      el.shadowRoot!.querySelector('[aria-live="polite"]')!.textContent
    ).to.contain('Working, 12s elapsed');
    expect(labelText(el)).to.equal('Working (30s)');
  });

  it('re-announces when the status actually changes', async () => {
    const el = await renderLine(state());
    el.state = state({
      status: 'waiting_for_approval',
      label: 'Waiting for approval',
      detail: '1 pending',
      pendingApprovalCount: 1,
    });
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('[aria-live="polite"]')!.textContent
    ).to.contain('Waiting for approval');
  });

  it('says nothing rather than guessing when nothing was observed', async () => {
    const el = await renderLine(
      state({
        status: 'unavailable',
        label: 'Activity unavailable',
        detail: null,
      })
    );

    expect(
      el
        .shadowRoot!.querySelector('[data-testid="live-activity-label"]')!
        .textContent?.trim()
    ).to.equal('Activity unavailable');
  });
});

describe('session-live-activity approval age', () => {
  it('approval age is seconds, not hours, for an offset-less UTC timestamp', async () => {
    const requestedAt = Date.UTC(2026, 9, 2, 10, 0, 0);
    const now = requestedAt + 30_000;
    const value = deriveLiveSessionState({
      events: [],
      pendingApprovals: [
        // The backend used to emit naive UTC; a local parse shifted the age
        // by the viewer's timezone offset.
        { status: 'pending', requested_at: '2026-10-02T10:00:00' } as {
          status: string;
        },
      ],
      connected: true,
      now,
    });
    expect(value.since).to.equal(requestedAt);
    const el = await renderLine(value, now);
    expect(labelText(el)).to.equal('Waiting for approval (30s)');
  });
});

describe('session-live-activity ticking', () => {
  let clock: sinon.SinonFakeTimers;

  beforeEach(() => {
    clock = sinon.useFakeTimers({ shouldAdvanceTime: false });
  });

  afterEach(() => {
    sinon.restore();
  });

  async function mountBusy(now: number): Promise<SessionLiveActivity> {
    const el = document.createElement(
      'session-live-activity'
    ) as SessionLiveActivity;
    el.now = now;
    el.state = {
      status: 'model_processing',
      label: 'Model processing',
      detail: 'claude-sonnet-4',
      since: now - 12_000,
      pendingApprovalCount: 0,
      transport: 'live',
      lastUpdateAt: now - 12_000,
    };
    document.body.append(el);
    await el.updateComplete;
    return el;
  }

  it('keeps counting up instead of freezing on the last event', async () => {
    const el = await mountBusy(1_000_000);

    expect(labelText(el)).to.contain('12s');

    await clock.tickAsync(5000);
    await el.updateComplete;

    expect(labelText(el)).to.contain('17s');
  });

  it('stops the tick once the agent is no longer busy', async () => {
    const el = await mountBusy(1_000_000);

    el.state = { ...el.state!, status: 'idle', label: 'Idle', since: null };
    await el.updateComplete;
    const before = el.shadowRoot!.querySelector('.elapsed');

    await clock.tickAsync(5000);
    await el.updateComplete;

    // No timer is left running: the readout is gone and stays gone.
    expect(el.shadowRoot!.querySelector('.elapsed')).to.equal(before ?? null);
  });

  it('does not restart the counter at each tick', async () => {
    const el = await mountBusy(1_000_000);

    await clock.tickAsync(3000);
    await el.updateComplete;
    await clock.tickAsync(3000);
    await el.updateComplete;

    // 6s of ticking on top of the 12s already elapsed, not 6s total.
    expect(labelText(el)).to.contain('18s');
  });
});

import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import {
  unifiedWebSocketManager,
  ConnectionState,
} from '../services/unified-websocket-manager';
import type { ApprovalRequest } from '../types';
import './session-chat-view';
import type { SessionChatView } from './session-chat-view';
import './session-live-activity';
import { SessionLiveActivity } from './session-live-activity';

export function syntheticApproval(
  id = 'approval-example',
  session = 'session-a'
): ApprovalRequest {
  return {
    id,
    account_id: 'account-example',
    tool_configuration_id: 'tool-example',
    approval_workflow_id: 'workflow-example',
    execution_id: null,
    runtime_session_id: session,
    tool_name: 'terminal',
    summary: 'Run a synthetic workspace command',
    tool_args: { command: 'pwd' },
    agent_reasoning: 'Inspect the example workspace',
    status: 'pending',
    requested_at: '2026-10-02T10:00:00Z',
    resolved_at: null,
    expires_at: null,
    approver_comment: null,
  };
}
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('shared session approval controller', () => {
  let fetchStub: sinon.SinonStub;
  let callbacks: Map<string, (message: any) => void>;
  let stateCallback: (state: ConnectionState) => void;
  let rows: ApprovalRequest[];
  let permissions: string[] | null;
  beforeEach(() => {
    rows = [syntheticApproval()];
    permissions = null;
    callbacks = new Map();
    invalidateUserProfileCache();
    localStorage.setItem('accessToken', 'synthetic-token');
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTED);
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((topic, callback) => {
        callbacks.set(topic, callback);
        return () => {
          if (callbacks.get(topic) === callback) callbacks.delete(topic);
        };
      });
    sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .callsFake((callback) => {
        stateCallback = callback;
        return () => undefined;
      });
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/users/me'))
        return json({
          id: 'user-example',
          email: 'jane@example.com',
          permissions,
        });
      if (url.includes('/approval-requests?')) {
        const query = new URL(url, location.origin).searchParams;
        return json(
          rows
            .filter(
              (r) =>
                r.runtime_session_id === query.get('runtime_session_id') &&
                (!query.get('status') || r.status === query.get('status'))
            )
            .slice(
              Number(query.get('skip') || 0),
              Number(query.get('skip') || 0) + 100
            )
        );
      }
      if (url.includes('/approval-requests/'))
        return json(rows.find((r) => url.endsWith(r.id)));
      return json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    invalidateUserProfileCache();
    localStorage.removeItem('accessToken');
  });
  async function chat() {
    const element = await fixture<SessionChatView>(
      html`<session-chat-view .sessionId=${'session-a'}></session-chat-view>`
    );
    await waitUntil(() =>
      Boolean(element.shadowRoot?.querySelector('session-approval-card'))
    );
    return element;
  }
  it('renders a pending-only session with one persistent controller and bounded reads', async () => {
    const element = await chat();
    const controller = element.shadowRoot!.querySelector(
      'session-live-activity'
    );
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/approval-requests?'))
    ).to.have.length(2);
    expect(
      element.shadowRoot!.querySelectorAll('session-approval-card')
    ).to.have.length(1);
    element.events = [
      {
        id: 'event-example',
        execution_id: '',
        timestamp: '2026-10-02T10:01:00Z',
        type: 'model_gateway_call',
        payload: {
          tools: [
            {
              kind: 'call',
              call_id: 'tool-example',
              name: 'terminal',
              text: '{"command":"pwd"}',
            },
          ],
        },
      },
    ];
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('session-live-activity')).to.equal(
      controller
    );
    expect(
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/approval-requests?'))
    ).to.have.length(2);
  });
  it('opens the controller once when the session id arrives after the first render', async () => {
    // The status line connects before it knows its session, so the controller
    // starts on a later update. Opening from both the controller and the
    // update threw the first pass away and re-read the profile and approvals.
    const opened: string[] = [];
    sinon
      .stub(
        SessionLiveActivity.prototype as unknown as {
          open: () => Promise<void>;
        },
        'open'
      )
      .callsFake(function (this: SessionLiveActivity) {
        opened.push(this.sessionId);
        return Promise.resolve();
      });
    const element = await fixture<SessionChatView>(
      html`<session-chat-view></session-chat-view>`
    );
    const line = element.shadowRoot!.querySelector(
      'session-live-activity'
    ) as SessionLiveActivity;
    const readsFor = (session: string): number =>
      opened.filter((id) => id === session).length;
    expect(readsFor('session-a'), 'no session yet, nothing to read').to.equal(
      0
    );

    element.sessionId = 'session-a';
    await element.updateComplete;
    await line.updateComplete;
    expect(readsFor('session-a'), 'one read of the session, not two').to.equal(
      1
    );

    element.sessionId = 'session-b';
    await element.updateComplete;
    await line.updateComplete;
    expect(readsFor('session-b'), 'a switch re-reads exactly once').to.equal(1);
  });
  it('loads pending requests beyond the first historical page within the selected session', async () => {
    rows = Array.from({ length: 105 }, (_, i) => ({
      ...syntheticApproval(`approval-${i}`),
      status: i < 100 ? ('approved' as const) : ('pending' as const),
    }));
    rows.push(syntheticApproval('other', 'session-b'));
    const element = await chat();
    expect(
      element.shadowRoot!.querySelectorAll('session-approval-card')
    ).to.have.length(105);
    expect(element.shadowRoot!.textContent).not.to.include('other');
    for (const call of fetchStub
      .getCalls()
      .filter((c) => String(c.args[0]).includes('/approval-requests?')))
      expect(String(call.args[0])).to.include('runtime_session_id=session-a');
  });
  it('refreshes an approval event without a gateway request and keeps terminal history', async () => {
    rows = [];
    const element = await fixture<SessionChatView>(
      html`<session-chat-view .sessionId=${'session-a'}></session-chat-view>`
    );
    await waitUntil(() => callbacks.has('approvals'));
    rows = [syntheticApproval()];
    callbacks.get('approvals')!({
      type: 'approval_created',
      approval_request_id: rows[0].id,
      runtime_session_id: 'session-a',
    });
    await waitUntil(() =>
      Boolean(element.shadowRoot!.querySelector('session-approval-card'))
    );
    rows[0] = {
      ...rows[0],
      status: 'approved',
      resolved_at: '2026-10-02T10:02:00Z',
      decided_by_human: true,
    };
    callbacks.get('approvals')!({
      type: 'approval_approved',
      approval_request_id: rows[0].id,
      runtime_session_id: 'session-a',
    });
    await waitUntil(() =>
      element
        .shadowRoot!.querySelector('session-approval-card')!
        .shadowRoot!.textContent!.includes('Approved')
    );
    expect(
      element.shadowRoot!.querySelector('session-live-activity')!.shadowRoot!
        .textContent
    ).not.to.include('Waiting for approval');
  });
  it('expired approval removes Approve and Deny', async () => {
    const element = await chat();
    const card = () =>
      element.shadowRoot!.querySelector('session-approval-card')!.shadowRoot!;
    const buttons = () =>
      [...card().querySelectorAll('sl-button')].map((b) =>
        (b.textContent || '').trim()
      );
    await waitUntil(() => buttons().includes('Approve'));
    expect(buttons()).to.include('Deny');
    // The hook holding the approval gave up: the server marks it expired and
    // broadcasts that, and nobody may decide it any more.
    rows[0] = {
      ...rows[0],
      status: 'expired',
      resolved_at: '2026-10-02T10:09:00Z',
    };
    callbacks.get('approvals')!({
      type: 'approval_expired',
      approval_request_id: rows[0].id,
      runtime_session_id: 'session-a',
    });
    await waitUntil(() => !buttons().includes('Approve'));
    expect(buttons()).not.to.include('Deny');
    expect(
      element.shadowRoot!.querySelector('session-live-activity')!.shadowRoot!
        .textContent
    ).not.to.include('Waiting for approval');
  });
  it('ignores another session and does not regress a resolved request with stale pending detail', async () => {
    const element = await chat();
    const controller = element.shadowRoot!.querySelector<SessionLiveActivity>(
      'session-live-activity'
    )!;
    controller.updateRequest({ ...syntheticApproval(), status: 'approved' });
    controller.updateRequest(syntheticApproval());
    controller.updateRequest(syntheticApproval('other', 'session-b'));
    await element.updateComplete;
    expect(
      element.shadowRoot!.querySelectorAll('session-approval-card')
    ).to.have.length(1);
    expect(
      element.shadowRoot!.querySelector('session-approval-card')!.shadowRoot!
        .textContent
    ).to.include('Approved');
  });
  it('keeps viewers read-only and avoids approval subscription for users without visibility', async () => {
    permissions = ['view_approvals'];
    const element = await chat();
    expect(
      element
        .shadowRoot!.querySelector('session-approval-card')!
        .shadowRoot!.querySelector('.actions')
    ).to.equal(null);
    element.remove();
    invalidateUserProfileCache();
    permissions = [];
    fetchStub.resetHistory();
    const hidden = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
      ></session-live-activity>`
    );
    await hidden.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(callbacks.has('approvals')).to.equal(false);
    expect(
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/approval-requests'))
    ).to.have.length(0);
  });
  it('never says Reconnecting on a finished run (#3357)', async () => {
    rows = [];
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        ended
        .sessionId=${'session-a'}
      ></session-live-activity>`
    );
    stateCallback(ConnectionState.DISCONNECTED);
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).not.to.include('Reconnecting');
  });

  it('reconciles reconnect and suspends observed processing after transport loss', async () => {
    rows = [];
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
      ></session-live-activity>`
    );
    await waitUntil(() => callbacks.has('gateway_activity'));
    callbacks.get('gateway_activity')!({
      type: 'model_gateway_request_started',
      payload: {
        runtime_session_id: 'session-a',
        request_id: 'request-example',
        timestamp: new Date().toISOString(),
        model_alias: 'example-model',
      },
    });
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include('Working (');
    stateCallback(ConnectionState.DISCONNECTED);
    await element.updateComplete;
    // Only whole events can arrive now: the line says it is catching up.
    expect(element.shadowRoot!.textContent).to.include('Catching up');
    expect(element.shadowRoot!.textContent).to.include('Reconnecting');
    let reconciled = false;
    element.addEventListener(
      'session-live-reconcile',
      () => (reconciled = true)
    );
    stateCallback(ConnectionState.CONNECTED);
    await element.updateComplete;
    expect(reconciled).to.equal(true);
  });
  it('uses the refreshed server turn after reconnecting', async () => {
    rows = [];
    const started = '2026-10-02T09:00:00Z';
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
        .state=${state({ status: 'idle', label: 'Idle', since: null })}
        .now=${SINCE + 240_000}
        .turn=${{ sourceType: 'codex', turnState: 'working', turnStartedAt: started }}
      ></session-live-activity>`
    );
    await waitUntil(() => callbacks.has('runtime_sessions'));
    callbacks.get('runtime_sessions')!({
      type: 'runtime_session_prompt',
      timestamp: started,
      payload: { runtime_session_id: 'session-a' },
    });
    await element.updateComplete;
    expect(labelText(element)).to.include('Working (');
    stateCallback(ConnectionState.DISCONNECTED);
    element.turn = {
      sourceType: 'codex',
      turnState: 'your_turn',
      turnStartedAt: started,
      turnEndedAt: '2026-10-02T09:03:24Z',
    };
    stateCallback(ConnectionState.CONNECTED);
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include('Worked for 3m 24s');
  });
  it('keeps a working turn fresh when progress arrives after ten minutes', async () => {
    rows = [];
    const started = '2026-10-02T09:00:00Z';
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
        .state=${state({ status: 'idle', label: 'Idle', since: null })}
        .now=${SINCE + 660_000}
        .turn=${{ sourceType: 'codex', turnState: 'working', turnStartedAt: started }}
      ></session-live-activity>`
    );
    await waitUntil(() => callbacks.has('runtime_sessions'));
    expect(labelText(element)).to.equal('Idle');
    callbacks.get('runtime_sessions')!({
      type: 'runtime_session_tool_ended',
      timestamp: '2026-10-02T09:11:00Z',
      payload: { runtime_session_id: 'session-a' },
    });
    await element.updateComplete;
    expect(labelText(element)).to.include('Working (');
  });
  it('omits event age while reconnecting with no observed activity', async () => {
    rows = [];
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
        .state=${state({
          status: 'idle',
          label: 'Idle',
          since: null,
          lastUpdateAt: null,
        })}
        .now=${SINCE + 60_000}
        .turn=${{
          sourceType: 'codex',
          turnState: 'working',
          turnStartedAt: '2026-10-02T09:00:00Z',
        }}
      ></session-live-activity>`
    );
    await waitUntil(() => callbacks.has('runtime_sessions'));
    stateCallback(ConnectionState.DISCONNECTED);
    await element.updateComplete;
    expect(labelText(element)).to.equal('Catching up');
  });
  it('updates the line live from session_progress for its own session only', async () => {
    rows = [];
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
        .turn=${{ sourceType: 'codex' }}
      ></session-live-activity>`
    );
    await waitUntil(() => callbacks.has('session_progress'));
    const now = new Date().toISOString();
    const push = (payload: Record<string, unknown>) =>
      callbacks.get('session_progress')!({
        type: 'managed_agent_session_progress',
        timestamp: now,
        payload: { runtime_session_id: 'session-a', ...payload },
      });
    push({ kind: 'turn_started' });
    push({ kind: 'tool_start', tool_name: 'exec_command', command: 'ls' });
    callbacks.get('session_progress')!({
      type: 'managed_agent_session_progress',
      timestamp: now,
      payload: { runtime_session_id: 'session-b', kind: 'turn_completed' },
    });
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include(
      '· Running exec_command'
    );
    push({ kind: 'tool_end' });
    push({ kind: 'turn_completed', status: 'completed' });
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include('Worked for');
  });
  it('rejects late session A history after switching to session B', async () => {
    let finishA!: (response: Response) => void;
    fetchStub.callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/users/me'))
        return json({ id: 'user-example', permissions: null });
      if (url.includes('/approval-requests?')) {
        const params = new URL(url, location.origin).searchParams;
        if (params.get('runtime_session_id') === 'session-a')
          return new Promise((resolve) => (finishA = resolve));
        return json([syntheticApproval('approval-b', 'session-b')]);
      }
      return json({});
    });
    const element = await fixture<SessionChatView>(
      html`<session-chat-view .sessionId=${'session-a'}></session-chat-view>`
    );
    await waitUntil(() => Boolean(finishA));
    element.sessionId = 'session-b';
    await element.updateComplete;
    await waitUntil(() =>
      Boolean(
        element.shadowRoot!.querySelector('[data-approval-id="approval-b"]')
      )
    );
    finishA(json([syntheticApproval('approval-a', 'session-a')]));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(
      element.shadowRoot!.querySelector('[data-approval-id="approval-a"]')
    ).to.equal(null);
    expect(
      element.shadowRoot!.querySelectorAll('session-approval-card')
    ).to.have.length(1);
  });
  it('adds approvals while scrolled up without resuming follow-live', async () => {
    const events = Array.from({ length: 20 }, (_, i) => ({
      id: `event-${i}`,
      execution_id: 'execution-example',
      timestamp: `2026-10-02T10:${String(i).padStart(2, '0')}:00Z`,
      type: 'model_gateway_call',
      payload: {
        conversation_preview: {
          messages: [
            { role: 'user', source: 'request', text: `Example prompt ${i}` },
            {
              role: 'assistant',
              source: 'response',
              text: `Example reply ${i}`,
            },
          ],
        },
      },
    }));
    const element = await fixture<SessionChatView>(
      html`<session-chat-view
        style="height:250px"
        scrollable
        followLive
        .events=${events}
        .sessionId=${'session-a'}
      ></session-chat-view>`
    );
    await waitUntil(() =>
      Boolean(element.shadowRoot!.querySelector('session-approval-card'))
    );
    const thread = element.shadowRoot!.querySelector<HTMLElement>('.thread')!;
    thread.dispatchEvent(new WheelEvent('wheel', { bubbles: true }));
    thread.scrollTop = 0;
    thread.dispatchEvent(new Event('scroll'));
    const before = thread.scrollTop;
    element
      .shadowRoot!.querySelector<SessionLiveActivity>('session-live-activity')!
      .updateRequest({
        ...syntheticApproval('new-example'),
        requested_at: '2026-10-02T11:00:00Z',
      });
    await element.updateComplete;
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(thread.scrollTop).to.equal(before);
    expect(
      element.shadowRoot!.querySelector('[data-testid="jump-latest"]')
    ).not.to.equal(null);
  });
  it('ages unmatched native running evidence to unavailable without inventing completion', async () => {
    rows = [];
    const element = await fixture<SessionLiveActivity>(
      html`<session-live-activity
        .sessionId=${'session-a'}
        .activity=${[
          {
            activity_type: 'tool_call',
            timestamp: new Date(Date.now() - 180000).toISOString(),
            title: 'terminal',
            summary: 'pwd',
            status: 'running',
            tool_name: 'terminal',
          },
        ]}
      ></session-live-activity>`
    );
    await waitUntil(() => fetchStub.callCount >= 3);
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include('Activity unavailable');
    expect(element.shadowRoot!.textContent).not.to.include('Running terminal');
  });
  it('renders one card for a provably identical gateway/native call and removes its legacy step', async () => {
    const event = {
      id: 'gateway-example',
      execution_id: 'execution-example',
      timestamp: '2026-10-02T10:01:00Z',
      type: 'model_gateway_call',
      payload: {
        tools: [
          {
            kind: 'call',
            call_id: 'call-example',
            name: 'terminal',
            text: '{"command":"pwd"}',
          },
          { kind: 'result', call_id: 'call-example', text: 'Example result' },
        ],
        conversation_preview: {
          messages: [
            {
              role: 'tool',
              source: 'request',
              text: 'Example result',
              tool_call_ids: ['call-example'],
            },
          ],
        },
      },
    };
    const native = {
      activity_type: 'tool_call',
      activity_id: 'activity-example',
      timestamp: '2026-10-02T10:00:00Z',
      title: 'terminal',
      summary: 'pwd',
      status: 'running',
      tool_name: 'terminal',
      metadata: { tool_call_id: 'call-example' },
    } as import('../types').RuntimeSessionActivityItem;
    const element = await fixture<SessionChatView>(
      html`<session-chat-view
        .events=${[event]}
        .activity=${[native]}
      ></session-chat-view>`
    );
    expect(
      element.shadowRoot!.querySelectorAll('session-tool-card')
    ).to.have.length(1);
    expect(element.shadowRoot!.querySelector('.steps')).to.equal(null);
    const card = element.shadowRoot!.querySelector('session-tool-card')!;
    expect(card.shadowRoot!.textContent).to.include('completed');
    expect(element.shadowRoot!.textContent).not.to.include(
      'Message structure was unavailable'
    );
  });
  it('refetches approval-only state after a reconnect races an older pending snapshot', async () => {
    let releasePending!: (response: Response) => void;
    let pendingReads = 0;
    rows = [];
    fetchStub.callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/users/me'))
        return json({ id: 'user-example', permissions: null });
      if (url.includes('/approval-requests?')) {
        const params = new URL(url, location.origin).searchParams;
        if (params.get('status') === 'pending' && ++pendingReads === 1)
          return new Promise((resolve) => (releasePending = resolve));
        return json(rows);
      }
      return json({});
    });
    const element = await fixture<SessionChatView>(
      html`<session-chat-view .sessionId=${'session-a'}></session-chat-view>`
    );
    await waitUntil(() => Boolean(releasePending));
    stateCallback(ConnectionState.DISCONNECTED);
    rows = [syntheticApproval('during-disconnect')];
    stateCallback(ConnectionState.CONNECTED);
    releasePending(json([]));
    await waitUntil(() =>
      Boolean(
        element.shadowRoot!.querySelector(
          '[data-approval-id="during-disconnect"]'
        )
      )
    );
    expect(
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/approval-requests?'))
    ).to.have.length(4);
  });
  it('retains schema form input across repeated pending snapshots and view switches', async () => {
    rows = [
      {
        ...syntheticApproval(),
        question_schema: {
          type: 'object',
          properties: { note: { type: 'string' } },
          required: ['note'],
        },
      },
    ];
    const element = await chat();
    const card = element.shadowRoot!.querySelector('session-approval-card')!;
    const form =
      card.shadowRoot!.querySelector<import('./answer-form').AnswerForm>(
        'answer-form'
      )!;
    await form.updateComplete;
    const input = form.shadowRoot!.querySelector('sl-input') as HTMLElement & {
      value: string;
    };
    input.value = 'Example retained input';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await form.updateComplete;
    element
      .shadowRoot!.querySelector<SessionLiveActivity>('session-live-activity')!
      .updateRequest(JSON.parse(JSON.stringify(rows[0])));
    await element.updateComplete;
    await form.updateComplete;
    expect(form.answer.note).to.equal('Example retained input');
    element.liveEnabled = false;
    await element.updateComplete;
    element.liveEnabled = true;
    await element.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(card.shadowRoot!.querySelector('answer-form')).to.equal(form);
    expect(form.answer.note).to.equal('Example retained input');
  });
});

describe('session-live-activity inline approvals', () => {
  it('drops "Next pending approval" when the thread shows the card', async () => {
    const request = {
      id: 'request-1',
      status: 'pending',
      requested_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 600_000).toISOString(),
    };
    const render = async (inline: boolean): Promise<string> => {
      const el = await fixture<SessionLiveActivity>(
        html`<session-live-activity
          .inlineApprovals=${inline}
          .activity=${[
            {
              activity_type: 'tool_call',
              timestamp: new Date().toISOString(),
              title: 'Bash',
            },
          ]}
        ></session-live-activity>`
      );
      (el as unknown as { requests: unknown[] }).requests = [request];
      el.requestUpdate();
      await el.updateComplete;
      return el.shadowRoot!.textContent || '';
    };
    expect(await render(false)).to.contain('Next pending approval');
    expect(await render(true)).not.to.contain('Next pending approval');
  });
});
