import { aTimeout, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';

import './agent-talk-view.ts';
import type { AgentTalkView } from './agent-talk-view';
import { TALK_CHANNEL_NAME } from '../../utils/talk-channel';
import type { TalkChannelMessage } from '../../utils/talk-channel';
import { TALK_MESSAGE_SENT_EVENT } from '../../components/talk-composer';
import type { TalkComposer } from '../../components/talk-composer';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../../services/unified-websocket-manager';

const AGENT = {
  id: 'agent-1',
  display_name: 'Hermes',
  agent_kind: 'hermes',
  session_source_type: 'hermes',
  session_source_id: 'hermes-1',
  session_reference: null,
  lifecycle_state: 'active',
  activity_status: 'active_now',
  is_active_now: true,
  onboarding_state: 'fully_onboarded',
  live_validation_status: 'passed',
  control_state: 'plugin_connected',
  control_enabled: true,
  control_online: true,
  control_capabilities: ['send_text_prompt'],
  control_session_mode: 'remote',
};

const SESSION = {
  id: 'sess-1',
  title: 'Refactor the billing job',
  session_source_type: 'hermes',
  session_source_id: 'hermes-1',
  started_at: '2026-09-03T10:00:00Z',
  last_activity_at: '2026-09-03T10:30:00Z',
  is_active_now: true,
};

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** Everything this agent's window says on the talk channel, in order. */
function listenOnTalkChannel(): {
  messages: TalkChannelMessage[];
  close: () => void;
} {
  const messages: TalkChannelMessage[] = [];
  const channel = new BroadcastChannel(TALK_CHANNEL_NAME);
  channel.onmessage = (event: MessageEvent<TalkChannelMessage>) => {
    if (event.data?.agentId === 'agent-1') messages.push(event.data);
  };
  return { messages, close: () => channel.close() };
}

/** Is the operator looking at this window, or at something else? */
function setAttention(state: { hidden: boolean; focused: boolean }): void {
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    get: () => state.hidden,
  });
  sinon.stub(document, 'hasFocus').returns(state.focused);
}

describe('agent-talk-view', () => {
  let fetchStub: sinon.SinonStub;
  let defaultFetch: (input: RequestInfo | URL) => Promise<Response>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      (defaultFetch = async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/gateway-events')) {
          return jsonResponse({ logs: [], pagination: { has_more: false } });
        }
        if (url.includes('/activity')) return jsonResponse({ items: [] });
        if (url.includes('/approval-requests')) {
          return jsonResponse(
            url.includes('runtime_session_id') ? [] : [{ id: 'req-other' }]
          );
        }
        if (url.includes('/api/v1/agents/agent-1')) {
          return jsonResponse({ agent: AGENT, sessions: [SESSION] });
        }
        return new Response('{}', { status: 200 });
      })
    );
  });

  afterEach(() => {
    sinon.restore();
    delete (document as unknown as { hidden?: boolean }).hidden;
  });

  async function mount(search = '', width?: number): Promise<AgentTalkView> {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    if (width) el.style.width = `${width}px`;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search });
    document.body.append(el);
    await el.updateComplete;
    await waitUntil(() =>
      Boolean(el.shadowRoot!.querySelector('[data-testid="talk-agent-name"]'))
    );
    return el;
  }

  for (const width of [320, 360, 390, 640, 1440]) {
    it(`keeps responsive Talk identity readable and navigation reachable at ${width}px`, async () => {
      await loadShoelaceTokens();
      const el = await mount('', width - 32);
      try {
        for (const name of [
          'Claude Code',
          'releasevalidationorchestrator'.repeat(4),
        ]) {
          (el as any).agent = { ...AGENT, display_name: name };
          (el as any).sessions = [
            { ...SESSION, title: 'Reviewdeploymentchanges'.repeat(5) },
          ];
          await el.updateComplete;
          await new Promise(requestAnimationFrame);
          const header = el.shadowRoot!.querySelector('.talk-header')!;
          const bounds = header.getBoundingClientRect();
          const identity = header
            .querySelector('.identity')!
            .getBoundingClientRect();
          for (const selector of [
            '.name',
            '.subject',
            '.chip',
            'talk-session-picker',
            '.open-console',
          ]) {
            const item = header.querySelector<HTMLElement>(selector)!;
            const box = item.getBoundingClientRect();
            expect(box.width, selector).to.be.greaterThan(0);
            expect(box.left, selector).to.be.at.least(bounds.left);
            expect(box.right, selector).to.be.at.most(bounds.right);
            expect(item.scrollWidth, selector).to.be.at.most(
              item.clientWidth + 1
            );
            if (
              selector === 'talk-session-picker' ||
              selector === '.open-console'
            ) {
              expect(
                box.top >= identity.bottom || box.left >= identity.right,
                selector
              ).to.equal(true);
            }
          }
          if (name === 'Claude Code') {
            expect(
              header.querySelector('.name')!.getBoundingClientRect().width
            ).to.be.greaterThan(70);
          }
          expect(el.shadowRoot!.querySelector('talk-composer')).to.exist;
          if (width === 390 && name === 'Claude Code') {
            const trigger = header.querySelector<HTMLElement>(
              '[data-testid="talk-session-picker-trigger"]'
            )!;
            expect(trigger.textContent).to.contain('Sessions');
            trigger.focus();
            await sendKeys({ press: 'Tab' });
            expect(el.shadowRoot!.activeElement).to.equal(
              header.querySelector('.open-console')
            );
          }
        }
      } finally {
        el.remove();
      }
    });
  }

  it('provides a page heading with the current conversation as its accessible description', async () => {
    const el = await mount();
    const heading = el.shadowRoot!.querySelector('h1');
    expect(heading?.textContent?.trim()).to.equal('Hermes');
    const describedSubject = () =>
      el.shadowRoot!.getElementById(heading!.getAttribute('aria-describedby')!);
    await waitUntil(
      () => describedSubject()?.textContent?.trim() === SESSION.title,
      'The heading never described the loaded session',
      { timeout: 5000 }
    );
    expect(describedSubject()?.textContent?.trim()).to.equal(SESSION.title);
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="open-in-console"]')
        ?.getAttribute('href')
    ).to.equal('/console/agents/agent-1?session=sess-1');
    el.remove();
  });

  it('puts a status line under the input with the session model and cwd', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events'))
        return jsonResponse({ logs: [], pagination: { has_more: false } });
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) return jsonResponse([]);
      if (url.includes('/api/v1/agents/agent-1'))
        return jsonResponse({
          agent: AGENT,
          sessions: [
            { ...SESSION, latest_model_alias: 'opus', cwd: '/srv/billing' },
          ],
        });
      return new Response('{}', { status: 200 });
    });
    const el = await mount();
    const line = el.shadowRoot!.querySelector('talk-status-line')!;
    await waitUntil(() =>
      line.querySelector('[data-testid="talk-status-model"]')
    );
    // Below the composer, so it reads like the CLI's footer.
    expect(line.previousElementSibling?.tagName).to.equal('TALK-COMPOSER');
    expect(line.textContent).to.contain('opus');
    expect(line.textContent).to.contain('/srv/billing');
    expect(line.textContent).to.contain('remote control');
    el.remove();
  });

  it('bounds history on the initial and older transcript pages', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events'))
        return jsonResponse({
          logs: [],
          pagination: { has_more: true, next_offset: 20, next_cursor: 'ev-20' },
        });
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) return jsonResponse([]);
      if (url.includes('/api/v1/agents/agent-1'))
        return jsonResponse({ agent: AGENT, sessions: [SESSION] });
      return jsonResponse({});
    });
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    await (el as any).loadMoreEvents();
    const reads = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/gateway-events'));
    expect(reads).to.have.length(2);
    for (const read of reads) {
      const params = new URL(read, location.origin).searchParams;
      expect(params.get('history')).to.equal('delta');
      expect(params.get('history_window')).to.equal('40');
      // The first page is small: 50 turns of a long session came to
      // megabytes in one response.
      expect(params.get('limit')).to.equal('20');
    }
    const older = new URL(reads[1], location.origin).searchParams;
    expect(older.get('before')).to.equal('ev-20');
    expect(older.has('offset')).to.equal(false);
    el.remove();
  });

  it('uses the refreshed page cursor instead of the oldest retained row after a burst', async () => {
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    (el as any).events = Array.from({ length: 100 }, (_, i) => ({
      id: `old-${i}`,
      type: 'model_gateway_call',
      timestamp: '2026-01-01T00:00:00Z',
      payload: {},
    }));
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).includes('/gateway-events'))
        return jsonResponse({
          logs: [
            {
              id: 'new',
              type: 'model_gateway_call',
              timestamp: '2026-02-01T00:00:00Z',
              payload: {},
            },
          ],
          pagination: { has_more: true, next_offset: 20, next_cursor: 'new' },
        });
      if (String(input).includes('/activity'))
        return jsonResponse({ items: [] });
      return jsonResponse([]);
    });
    await (el as any).loadEvents('sess-1');
    expect((el as any).events).to.have.length(101);
    // Not old-99: a burst can add more than a page, and resuming below the
    // retained rows would skip the gap between them and the fresh page.
    expect((el as any).nextEventPage).to.deep.equal({ before: 'new' });
    await (el as any).loadMoreEvents();
    const last = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/gateway-events'))
      .at(-1)!;
    expect(new URL(last, location.origin).searchParams.get('before')).to.equal(
      'new'
    );
    expect((el as any).events).to.have.length(101);
    el.remove();
  });

  it('pages a server without next_cursor by offset, not by an ignored cursor', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events'))
        return jsonResponse({
          logs: [
            {
              id: 'e1',
              type: 'model_gateway_call',
              timestamp: '2026-02-01T00:00:00Z',
              payload: {},
            },
          ],
          pagination: { has_more: true, next_offset: 20 },
        });
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) return jsonResponse([]);
      if (url.includes('/api/v1/agents/agent-1'))
        return jsonResponse({ agent: AGENT, sessions: [SESSION] });
      return jsonResponse({});
    });
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    await (el as any).loadMoreEvents();
    const older = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/gateway-events'))
      .at(-1)!;
    const params = new URL(older, location.origin).searchParams;
    expect(params.get('offset')).to.equal('20');
    expect(params.has('before')).to.equal(false);
    el.remove();
  });

  it('coalesces in-flight refresh bursts into one trailing transcript read', async () => {
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    let finish!: (response: Response) => void;
    let reads = 0;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events')) {
        reads += 1;
        if (reads === 1)
          return new Promise<Response>((resolve) => {
            finish = resolve;
          });
        return jsonResponse({ logs: [], pagination: { has_more: false } });
      }
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      return jsonResponse([]);
    });
    const first = (el as any).loadEvents('sess-1');
    await waitUntil(() => Boolean(finish));
    for (let i = 0; i < 100; i++) void (el as any).loadEvents('sess-1');
    await aTimeout(20);
    expect(reads).to.equal(1);
    finish(jsonResponse({ logs: [], pagination: { has_more: false } }));
    await first;
    await waitUntil(() => reads === 2);
    await aTimeout(20);
    expect(reads).to.equal(2);
    el.remove();
  });

  it('queues an older-page click behind a live read and keeps the button busy', async () => {
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    (el as any).hasMoreEvents = true;
    (el as any).nextEventPage = { before: 'ev-50' };
    let finish!: (response: Response) => void;
    const offsets: string[] = [];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events')) {
        const params = new URL(url, location.origin).searchParams;
        offsets.push(params.get('before') ?? params.get('offset')!);
        if (offsets.length === 1)
          return new Promise<Response>((resolve) => {
            finish = resolve;
          });
        return jsonResponse({ logs: [], pagination: { has_more: false } });
      }
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      return jsonResponse([]);
    });
    try {
      const live = (el as any).loadEvents('sess-1');
      await waitUntil(() => !!finish);
      void (el as any).loadEvents('sess-1');
      await (el as any).loadMoreEvents();
      await el.updateComplete;
      expect(
        (el.shadowRoot!.querySelector('session-chat-view') as any)
          .loadingMoreEvents
      ).to.equal(true);
      expect(offsets).to.deep.equal(['0']);
      finish(
        jsonResponse({
          logs: [],
          pagination: { has_more: true, next_offset: 20, next_cursor: 'ev-20' },
        })
      );
      await live;
      await waitUntil(() => offsets.length === 3);
      expect(offsets).to.deep.equal(['0', 'ev-20', '0']);
    } finally {
      el.remove();
    }
  });

  it('routes top-level-only control acknowledgements to the composer and refreshes', async () => {
    const el = await mount('?session=sess-1');
    await waitUntil(() => !(el as any).loadingEvents);
    const composer = el.shadowRoot!.querySelector('talk-composer')!;
    const realtime = sinon.stub(composer as any, 'handleRealtime');
    const refresh = sinon.stub(el as any, 'scheduleReload');
    const turn = sinon.stub(el as any, 'noteAgentTurn');
    try {
      const message = {
        type: 'agent_control_ack',
        managed_agent_id: 'agent-1',
        runtime_session_id: 'sess-1',
        payload: { name: 'ack', message_id: 'command-1', agent_payload: {} },
      };
      (el as any).handleActivity(message);
      expect(realtime.calledOnceWithExactly(message)).to.equal(true);
      expect(refresh.callCount).to.equal(1);
      expect(turn.callCount).to.equal(1);
      (el as any).handleActivity({
        ...message,
        managed_agent_id: 'other-agent',
      });
      expect(refresh.callCount).to.equal(1);
    } finally {
      el.remove();
    }
  });

  it('fills the viewport and never scrolls the page', async () => {
    const el = await mount();
    const styles = getComputedStyle(el);
    expect(styles.display).to.equal('flex');
    expect(styles.flexDirection).to.equal('column');
    expect(styles.overflow).to.equal('hidden');
    // The thread owns the scroll so the composer stays pinned.
    const chat = el.shadowRoot!.querySelector('session-chat-view')!;
    expect(chat.hasAttribute('scrollable')).to.be.true;
    expect(el.shadowRoot!.querySelector('talk-composer')).to.exist;
    el.remove();
  });

  it('names the agent, the session and the way back to the console', async () => {
    const el = await mount('?session=sess-1');
    expect(
      el.shadowRoot!.querySelector('[data-testid="talk-agent-name"]')!
        .textContent
    ).to.contain('Hermes');
    expect(
      el.shadowRoot!.querySelector('[data-testid="talk-session-subject"]')!
        .textContent
    ).to.contain('Refactor the billing job');
    const link = el.shadowRoot!.querySelector(
      '[data-testid="open-in-console"]'
    ) as HTMLAnchorElement;
    expect(link.getAttribute('href')).to.equal(
      '/console/agents/agent-1?session=sess-1'
    );
    el.remove();
  });

  it('titles the window with the session, the agent and a short id', async () => {
    const before = document.title;
    const el = await mount('?window=1&session=sess-1');
    expect(document.title).to.match(
      /^Refactor the billing job · Hermes · S-SESS(?: · .+)?$/
    );
    el.remove();
    await el.updateComplete;
    expect(document.title).to.equal(before);
  });

  it('asks the shell for the whole viewport', async () => {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    const seen: unknown[] = [];
    document.body.addEventListener(
      'request-full-bleed',
      (event) => seen.push((event as CustomEvent).detail),
      { once: true }
    );
    document.body.append(el);
    await el.updateComplete;
    expect(seen).to.deep.equal([true]);
    el.remove();
  });

  it('picks the live session when the url does not name one', async () => {
    const el = await mount();
    // The agent renders first; the session is picked by a later read.
    await waitUntil(() => (el as any).sessionId);
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="talk-session-subject"]')!
        .textContent
    ).to.contain('Refactor the billing job');
    el.remove();
  });

  it('lands on the latest real conversation, not a leftover setup session', async () => {
    const original = defaultFetch;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/v1/agent-sessions')) {
        return jsonResponse({
          items: [
            {
              runtime_session_id: 'sess-other-agent',
              managed_agent_id: 'agent-2',
            },
            { runtime_session_id: 'sess-talked', managed_agent_id: 'agent-1' },
          ],
          next_cursor: null,
        });
      }
      return original(input);
    });
    const el = await mount();
    await waitUntil(() => (el as any).sessionId === 'sess-talked');
    // It is not on the agent's recent page, so its row is read to name the
    // header and the composer instead of "No session yet" and a bare id.
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('sess-talked'))
    );
    el.remove();
  });

  it('opens a fresh start when the agent has no conversation yet', async () => {
    const original = defaultFetch;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).includes('/api/v1/agent-sessions')) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return original(input);
    });
    const el = await mount();
    // sessionResolved flips before the lookup it guards has answered.
    await waitUntil(
      () => (el as any).awaitingNewSession,
      'the empty lookup opens a fresh start'
    );
    expect((el as any).sessionId).to.equal(null);
    el.remove();
  });

  it("hands a queued bubble's cancel to the composer", async () => {
    const el = await mount('?session=sess-1');
    const composer = el.shadowRoot!.querySelector('talk-composer') as any;
    const cancel = sinon.stub(composer, 'cancelQueuedPrompt').resolves();
    el.shadowRoot!.querySelector('session-chat-view')!.dispatchEvent(
      new CustomEvent('talk-cancel-queued', {
        detail: { commandId: 'cmd-queued' },
        bubbles: true,
        composed: true,
      })
    );
    expect(cancel.calledOnceWith('cmd-queued')).to.equal(true);
    el.remove();
  });

  it('calls an exited Claude Code session idle, not ended', async () => {
    const el = await mount('?session=sess-1');
    const ended = {
      id: 'sess-1',
      ended_at: '2026-12-06T10:00:00Z',
      turn_state: 'ended',
    };
    (el as any).sessions = [ended];
    const chip = (agent: object) => (el as any).headerChip(agent)?.label;
    expect(chip({ ...AGENT, session_source_type: 'claude_code' })).to.equal(
      'Idle'
    );
    expect(chip({ ...AGENT, session_source_type: 'hermes' })).to.equal('Ended');
    el.remove();
  });

  it('does not say MCP only while remote control is connected', async () => {
    const el = await mount('?session=sess-1');
    (el as any).agent = {
      ...AGENT,
      onboarding_state: 'mcp_proxy_only',
      control_online: true,
    };
    await el.updateComplete;
    const header = el.shadowRoot!.querySelector('.talk-header')!;
    expect(header.textContent).to.not.contain('MCP only');
    (el as any).agent = {
      ...AGENT,
      onboarding_state: 'mcp_proxy_only',
      control_online: false,
      is_active_now: false,
      activity_status: 'idle',
    };
    await el.updateComplete;
    expect(header.textContent).to.contain('MCP only');
    el.remove();
  });

  it('does not say Own model login while remote control is connected', async () => {
    const el = await mount('?session=sess-1');
    (el as any).agent = {
      ...AGENT,
      onboarding_state: 'mcp_proxy_only',
      model_routing_disabled: true,
      control_online: true,
    };
    await el.updateComplete;
    const header = el.shadowRoot!.querySelector('.talk-header')!;
    expect(header.textContent).to.not.contain('Own model login');
    (el as any).agent = {
      ...AGENT,
      onboarding_state: 'mcp_proxy_only',
      model_routing_disabled: true,
      control_online: false,
      is_active_now: false,
      activity_status: 'idle',
    };
    await el.updateComplete;
    expect(header.textContent).to.contain('Own model login');
    el.remove();
  });

  it('flags an agent turn that arrives while the window is not focused', async () => {
    setAttention({ hidden: true, focused: false });
    const listener = listenOnTalkChannel();
    const el = await mount('?window=1&session=sess-1');

    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-1' },
    });

    await waitUntil(
      () => listener.messages.some((message) => message.type === 'message'),
      'the window never announced the unread turn'
    );
    listener.close();
    el.remove();
  });

  it('does not flag the operator’s own send', async () => {
    // Hidden, so a stray post would be visible: the send itself is what must
    // not raise the dot, not the focus state.
    setAttention({ hidden: true, focused: false });
    const listener = listenOnTalkChannel();
    const el = await mount('?window=1&session=sess-1');

    el.dispatchEvent(
      new CustomEvent(TALK_MESSAGE_SENT_EVENT, { bubbles: true })
    );

    await aTimeout(50);
    expect(listener.messages.map((message) => message.type)).to.not.contain(
      'message'
    );
    listener.close();
    el.remove();
  });

  it('does not flag a turn the operator is already watching', async () => {
    setAttention({ hidden: false, focused: true });
    const listener = listenOnTalkChannel();
    const el = await mount('?window=1&session=sess-1');

    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-1' },
    });

    await aTimeout(50);
    expect(listener.messages.map((message) => message.type)).to.not.contain(
      'message'
    );
    listener.close();
    el.remove();
  });

  it('announces the window on the talk channel in window mode', async () => {
    const listener = listenOnTalkChannel();
    const el = await mount('?window=1&session=sess-1');

    await waitUntil(
      () => listener.messages.some((message) => message.type === 'open'),
      'the window never announced itself'
    );
    listener.close();
    el.remove();
  });

  it('posts no heartbeat from the in-page form', async () => {
    // DESIGN: one chip per open talk *window*. On the page (and on a phone,
    // where Talk navigates instead of opening a window) the chip would point
    // at the tab the operator is already reading.
    const listener = listenOnTalkChannel();
    const el = await mount('?session=sess-1');

    await aTimeout(50);
    expect(listener.messages.map((message) => message.type)).to.not.contain(
      'open'
    );
    expect(listener.messages).to.have.length(0);

    // Closing the page says nothing either.
    el.remove();
    await aTimeout(50);
    expect(listener.messages).to.have.length(0);
    listener.close();
  });

  it('raises no unread dot from the in-page form', async () => {
    setAttention({ hidden: true, focused: false });
    const listener = listenOnTalkChannel();
    const el = await mount('?session=sess-1');

    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-1' },
    });

    await aTimeout(50);
    expect(listener.messages).to.have.length(0);
    listener.close();
    el.remove();
  });

  it('reports the entry point that opened it as the composer source', async () => {
    const el = await mount('?window=1&session=sess-1&source=agent-detail-view');
    const composer = el.shadowRoot!.querySelector(
      'talk-composer'
    ) as TalkComposer;
    expect(composer.sourceContext).to.equal('agent-detail-view');
    el.remove();
  });

  it('falls back to the page shape when no entry point is named', async () => {
    const el = await mount('?window=1&session=sess-1');
    const composer = el.shadowRoot!.querySelector(
      'talk-composer'
    ) as TalkComposer;
    expect(composer.sourceContext).to.equal('talk-window');
    el.remove();
  });
});

describe('agent-talk-view approvals', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events')) {
        return jsonResponse({ logs: [], pagination: { has_more: false } });
      }
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) {
        return jsonResponse([
          {
            id: 'req-1',
            status: 'pending',
            requested_at: '2026-10-02T09:00:00Z',
          },
        ]);
      }
      if (url.includes('/api/v1/agents/agent-1')) {
        return jsonResponse({ agent: AGENT, sessions: [SESSION] });
      }
      return new Response('{}', { status: 200 });
    });
  });

  afterEach(() => {
    sinon.restore();
    delete (document as unknown as { hidden?: boolean }).hidden;
  });

  function approvalCalls(): string[] {
    return fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/approval-requests'));
  }

  it('scopes the approval read to the followed session, never the account', async () => {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    document.body.append(el);
    await waitUntil(() => approvalCalls().length > 0);

    const calls = approvalCalls();
    expect(calls[0]).to.contain('runtime_session_id=sess-1');
    expect(calls[0]).to.contain('status=pending');
    el.remove();
  });

  it('tells the conversation it is waiting on a decision', async () => {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    document.body.append(el);
    await waitUntil(() => approvalCalls().length > 0);
    const chat = el.shadowRoot!.querySelector('session-chat-view') as
      | (HTMLElement & {
          pendingApprovals?: Array<{ id: string; status: string }>;
        })
      | null;
    expect(chat).to.not.equal(null);
    // Wait for the state, not for the request: the read is async, so asserting
    // that a fetch happened can pass a microtask before the render.
    await waitUntil(() => (chat!.pendingApprovals?.length ?? 0) > 0, '', {
      timeout: 3000,
    });
    expect(chat!.pendingApprovals?.map((row) => row.id)).to.deep.equal([
      'req-1',
    ]);
    el.remove();
  });

  it('reloads approvals when a flat approval_created event arrives', async () => {
    const callbacks = new Map<
      string,
      (message: Record<string, unknown>) => void
    >();
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((topic: string, callback: (message: unknown) => void) => {
        callbacks.set(
          topic,
          callback as (message: Record<string, unknown>) => void
        );
        return () => {
          callbacks.delete(topic);
        };
      });
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTED);
    sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .returns(() => undefined);
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();

    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    document.body.append(el);
    await waitUntil(() => approvalCalls().length > 0);
    const before = approvalCalls().length;
    const onApproval = callbacks.get('approvals');
    expect(onApproval, 'approvals subscription').to.not.equal(undefined);
    onApproval!({
      type: 'approval_created',
      runtime_session_id: 'sess-1',
    });
    await waitUntil(() => approvalCalls().length > before);
    expect(approvalCalls().at(-1)).to.contain('runtime_session_id=sess-1');
    el.remove();
  });
});

describe('agent-talk-view session integrity', () => {
  const OTHER = {
    ...SESSION,
    id: 'sess-2',
    title: 'Fix the flaky login test',
    last_activity_at: '2026-09-03T10:20:00Z',
  };
  let fetchStub: sinon.SinonStub;
  let sessions: Array<Record<string, unknown>>;
  let agentOverrides: Record<string, unknown>;
  let agentFailure: boolean;
  let eventPages: Map<string, () => Promise<Response>>;

  function eventsFor(sessionId: string, ids: string[], hasMore = false) {
    return jsonResponse({
      logs: ids.map((id, index) => ({
        id,
        execution_id: 'exec-1',
        timestamp: `2026-09-03T10:0${index}:00Z`,
        type: 'model_gateway_call',
        runtime_session_id: sessionId,
        payload: {
          outcome: 'success',
          conversation_preview: {
            messages: [{ source: 'request', role: 'user', text: id }],
          },
        },
      })),
      pagination: {
        has_more: hasMore,
        next_offset: ids.length,
        next_cursor: hasMore ? ids[ids.length - 1] : null,
      },
    });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    sessions = [SESSION, OTHER];
    agentOverrides = {};
    agentFailure = false;
    eventPages = new Map();
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      const match = url.match(/runtime-sessions\/([^/]+)\/gateway-events/);
      if (match || url.includes('/gateway-events')) {
        const sessionId = match?.[1] ?? 'unknown';
        const params = new URL(url, 'http://x').searchParams;
        // Older pages are read by cursor, the first page at offset 0.
        const page = params.get('before') ?? params.get('offset');
        const custom = eventPages.get(`${sessionId}:${page}`);
        if (custom) return custom();
        return eventsFor(sessionId, [`${sessionId}-e1`]);
      }
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) return jsonResponse([]);
      if (url.includes('/control/')) {
        return jsonResponse({ command_id: 'cmd-1', status: 'delivered' });
      }
      if (url.includes('/api/v1/agents/agent-1')) {
        if (agentFailure) return new Response('down', { status: 500 });
        return jsonResponse({
          agent: { ...AGENT, ...agentOverrides },
          sessions,
        });
      }
      return new Response('{}', { status: 200 });
    });
  });

  afterEach(() => {
    sinon.restore();
  });

  async function mount(search = '', width?: number): Promise<AgentTalkView> {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search });
    document.body.append(el);
    await waitUntil(() =>
      Boolean(el.shadowRoot!.querySelector('[data-testid="talk-agent-name"]'))
    );
    await waitUntil(() => chat(el).events.length > 0);
    return el;
  }

  function chat(el: AgentTalkView) {
    return el.shadowRoot!.querySelector('session-chat-view') as HTMLElement & {
      sessionId: string;
      events: Array<{ id: string }>;
      pending: Array<{ id: string }>;
      pendingApprovals: unknown[];
    };
  }

  function composer(el: AgentTalkView): TalkComposer {
    return el.shadowRoot!.querySelector('talk-composer') as TalkComposer;
  }

  function subject(el: AgentTalkView): string {
    return (
      el.shadowRoot!.querySelector('[data-testid="talk-session-subject"]')!
        .textContent || ''
    );
  }

  function controlBodies(): Array<Record<string, unknown>> {
    return fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/control/command'))
      .map((call) => JSON.parse(call.args[1].body));
  }

  async function typeAndSend(el: AgentTalkView, text: string): Promise<void> {
    const box = composer(el).shadowRoot!.querySelector(
      '[data-testid="composer-input"]'
    ) as HTMLElement & { value: string };
    box.value = text;
    box.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await composer(el).updateComplete;
    box.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
  }

  it('stays on the open session when another live session of the same agent reports activity', async () => {
    const el = await mount();
    expect(chat(el).sessionId).to.equal('sess-1');
    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-2' },
    });
    await aTimeout(50);
    await el.updateComplete;
    expect(chat(el).sessionId).to.equal('sess-1');
    expect(subject(el)).to.contain('Refactor the billing job');
    expect(chat(el).events.map((event) => event.id)).to.deep.equal([
      'sess-1-e1',
    ]);
    el.remove();
  });

  it('shows a switch notice for a new session without switching', async () => {
    const el = await mount();
    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-2' },
    });
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="session-notice"]')
    );
    const notice = el.shadowRoot!.querySelector(
      '[data-testid="session-notice"]'
    ) as HTMLElement;
    expect(notice.getAttribute('aria-live')).to.equal('polite');
    expect(notice.textContent).to.contain(
      'New session: Fix the flaky login test.'
    );
    expect(chat(el).sessionId).to.equal('sess-1');

    (
      notice.querySelector(
        '[data-testid="session-notice-switch"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => chat(el).sessionId === 'sess-2');
    await waitUntil(() => chat(el).events[0]?.id === 'sess-2-e1');
    el.remove();
  });

  it("drops a stale new-session notice once the operator's own session starts", async () => {
    const el = await mount('?session=sess-1');
    (el as any).awaitingNewSession = true;
    (el as any).sessionId = null;
    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-2' },
    });
    await waitUntil(() => (el as any).noticeSessionId === 'sess-2');
    el.dispatchEvent(
      new CustomEvent(TALK_MESSAGE_SENT_EVENT, {
        bubbles: true,
        detail: { response: { target_session_id: 'sess-3' } },
      })
    );
    expect((el as any).noticeSessionId).to.equal(null);
    el.remove();
  });

  it('switching from the picker loads that session and clears pending, events and approvals', async () => {
    fetchStub
      .withArgs(sinon.match(/control\/command/))
      .resolves(new Response('nope', { status: 500 }));
    const el = await mount();
    await typeAndSend(el, 'for session one');
    await waitUntil(() => chat(el).pending.length === 1);

    const picker = el.shadowRoot!.querySelector('talk-session-picker')!;
    expect(picker.shadowRoot, 'light DOM, content stays visible').to.equal(
      null
    );
    const option = picker.querySelector(
      '[data-session-id="sess-2"]'
    ) as HTMLElement;
    expect(option.textContent).to.contain('Fix the flaky login test');
    option.click();

    await waitUntil(() => chat(el).sessionId === 'sess-2');
    expect(chat(el).pending).to.have.length(0);
    expect(chat(el).pendingApprovals).to.have.length(0);
    await waitUntil(() => chat(el).events[0]?.id === 'sess-2-e1');
    expect(chat(el).events).to.have.length(1);
    el.remove();
  });

  it('New session sends start_new_session with no target_session_id', async () => {
    const el = await mount();
    const picker = el.shadowRoot!.querySelector('talk-session-picker')!;
    (
      picker.querySelector('[data-testid="talk-new-session"]') as HTMLElement
    ).click();
    await waitUntil(() => composer(el).sessionId === null);
    expect(chat(el).events).to.have.length(0);
    await typeAndSend(el, 'start fresh');
    await waitUntil(() => controlBodies().length === 1);
    const body = controlBodies()[0];
    expect(body.start_new_session).to.equal(true);
    expect(body.target_session_id ?? null).to.equal(null);
    el.remove();
  });

  it('/new starts a new session', async () => {
    const el = await mount();
    await typeAndSend(el, '/new');
    await waitUntil(() => composer(el).sessionId === null);
    expect(controlBodies()).to.have.length(0);
    await typeAndSend(el, 'start fresh');
    await waitUntil(() => controlBodies().length === 1);
    expect(controlBodies()[0].start_new_session).to.equal(true);
    el.remove();
  });

  it('/resume opens the picker', async () => {
    const el = await mount();
    const dropdown = el
      .shadowRoot!.querySelector('talk-session-picker')!
      .querySelector('sl-dropdown') as HTMLElement & { open: boolean };
    expect(dropdown.open).to.equal(false);
    await typeAndSend(el, '/resume');
    await waitUntil(() => dropdown.open, 'picker did not open');
    // Focus is in the list, so Esc closes the picker and interrupts nothing.
    const picker = el.shadowRoot!.querySelector('talk-session-picker')!;
    await waitUntil(() => picker.contains(el.shadowRoot!.activeElement));
    el.shadowRoot!.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Escape',
        bubbles: true,
        composed: true,
      })
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[1]?.body ?? '').includes('"interrupt":true')
        )
    ).to.equal(false);
    expect(controlBodies()).to.have.length(0);
    el.remove();
  });

  it('New session opens the session the send created and clears its echoed bubble', async () => {
    let activity: unknown[] = [];
    fetchStub.withArgs(sinon.match(/control\/command/)).callsFake(async () =>
      jsonResponse({
        command_id: 'cmd-new',
        status: 'delivered',
        // The agent's existing binding, not the session this send created.
        runtime_session_id: 'sess-1',
        target_session_id: 'sess-new',
      })
    );
    fetchStub
      .withArgs(sinon.match(/sess-new\/activity/))
      .callsFake(async () => jsonResponse({ items: activity }));
    const el = await mount();
    (
      el
        .shadowRoot!.querySelector('talk-session-picker')!
        .querySelector('[data-testid="talk-new-session"]') as HTMLElement
    ).click();
    await waitUntil(() => composer(el).sessionId === null);

    // Before the send, another session's traffic is offered, not opened.
    el.receiveActivity({
      payload: { managed_agent_id: 'agent-1', runtime_session_id: 'sess-2' },
    });
    await aTimeout(50);
    expect(chat(el).sessionId).to.equal('');
    expect(el.shadowRoot!.querySelector('[data-testid="session-notice"]')).to
      .exist;

    activity = [
      {
        activity_type: 'agent_control_message',
        timestamp: '2026-09-03T11:00:00Z',
        title: 'start fresh',
        summary: 'start fresh',
        metadata: { command_id: 'cmd-new' },
      },
    ];
    await typeAndSend(el, 'start fresh');
    await waitUntil(() => chat(el).sessionId === 'sess-new');
    await waitUntil(() => composer(el).pendingMessages.length === 0);
    el.remove();
  });

  it('streams the reply of a turn sent from New session into the session it opened', async () => {
    fetchStub.withArgs(sinon.match(/control\/command/)).callsFake(async () =>
      jsonResponse({
        command_id: 'cmd-new',
        status: 'delivered',
        runtime_session_id: 'sess-1',
        target_session_id: 'sess-new',
      })
    );
    const el = await mount();
    (
      el
        .shadowRoot!.querySelector('talk-session-picker')!
        .querySelector('[data-testid="talk-new-session"]') as HTMLElement
    ).click();
    await waitUntil(() => composer(el).sessionId === null);
    await typeAndSend(el, 'start fresh');
    await waitUntil(() => chat(el).sessionId === 'sess-new');
    // The server scopes a command turn's deltas to the command's tracking
    // session, which is the target_session_id the send returned.
    el.receiveSessionProgress({
      managed_agent_id: 'agent-1',
      runtime_session_id: 'sess-new',
      payload: {
        kind: 'assistant_delta',
        turn_id: 'turn-1',
        item_id: 'turn-1:1:0',
        delta: 'On it',
        seq: 2,
      },
    });
    await waitUntil(() => chat(el).liveReply === 'On it');
    el.remove();
  });

  it('a load-more page resolving after a switch is discarded', async () => {
    let releasePage: (response: Response) => void = () => undefined;
    eventPages.set('sess-1:0', async () =>
      eventsFor('sess-1', ['sess-1-e1'], true)
    );
    eventPages.set(
      'sess-1:sess-1-e1',
      () => new Promise<Response>((resolve) => (releasePage = resolve))
    );
    const el = await mount();
    chat(el).dispatchEvent(
      new CustomEvent('session-events-page-requested', { bubbles: true })
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('before=sess-1-e1'))
    );
    (
      el
        .shadowRoot!.querySelector('talk-session-picker')!
        .querySelector('[data-session-id="sess-2"]') as HTMLElement
    ).click();
    await waitUntil(() => chat(el).events[0]?.id === 'sess-2-e1');
    releasePage(eventsFor('sess-1', ['sess-1-old']));
    await aTimeout(50);
    expect(chat(el).events.map((event) => event.id)).to.deep.equal([
      'sess-2-e1',
    ]);
    el.remove();
  });

  it('a failed load-more page does not mark the session as failed to load', async () => {
    eventPages.set('sess-1:0', async () =>
      eventsFor('sess-1', ['sess-1-e1'], true)
    );
    eventPages.set(
      'sess-1:sess-1-e1',
      async () => new Response('down', { status: 500 })
    );
    const el = await mount();
    chat(el).dispatchEvent(
      new CustomEvent('session-events-page-requested', { bubbles: true })
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('before=sess-1-e1'))
    );
    await aTimeout(50);
    await el.updateComplete;
    expect(composer(el).sessionLoadFailed).to.equal(false);
    el.remove();
  });

  it('refetches the open session on socket reconnect', async () => {
    // Other parts of the page listen too; tell every listener.
    const listeners: Array<(state: ConnectionState) => void> = [];
    const onState = (state: ConnectionState) =>
      listeners.forEach((listener) => listener(state));
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => undefined);
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTED);
    sinon.stub(unifiedWebSocketManager, 'onStateChange').callsFake((cb) => {
      listeners.push(cb as (state: ConnectionState) => void);
      return () => undefined;
    });
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    const el = await mount();
    const eventCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).includes('sess-1/gateway-events')
        ).length;
    const before = eventCalls();
    onState(ConnectionState.DISCONNECTED);
    onState(ConnectionState.CONNECTED);
    await waitUntil(() => eventCalls() > before);
    expect(chat(el).sessionId).to.equal('sess-1');
    el.remove();
  });

  it('shows a reload error and keeps the thread', async () => {
    const el = await mount();
    agentFailure = true;
    (el as unknown as { load: () => Promise<void> }).load();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="talk-error"]')
    );
    expect(
      el.shadowRoot!.querySelector('[data-testid="talk-error"]')!.textContent
    ).to.contain('Failed to fetch managed agent');
    expect(chat(el).events.map((event) => event.id)).to.deep.equal([
      'sess-1-e1',
    ]);
    el.remove();
  });

  it('refocuses the input after a session switch and after retry', async () => {
    const el = await mount();
    const focus = sinon.spy(composer(el), 'focusInput');
    (
      el
        .shadowRoot!.querySelector('talk-session-picker')!
        .querySelector('[data-session-id="sess-2"]') as HTMLElement
    ).click();
    await waitUntil(() => focus.callCount === 1);
    el.dispatchEvent(
      new CustomEvent('talk-retry', {
        detail: { id: 'missing' },
        bubbles: true,
      })
    );
    await waitUntil(() => focus.callCount === 2);
    el.remove();
  });

  it('drops a reload error that resolves after a switch', async () => {
    const el = await mount();
    let failAgent: (response: Response) => void = () => undefined;
    fetchStub
      .withArgs(sinon.match(/\/api\/v1\/agents\/agent-1/))
      .callsFake(
        () => new Promise<Response>((resolve) => (failAgent = resolve))
      );
    void (el as unknown as { load: () => Promise<void> }).load();
    (
      el
        .shadowRoot!.querySelector('talk-session-picker')!
        .querySelector('[data-session-id="sess-2"]') as HTMLElement
    ).click();
    await waitUntil(() => chat(el).events[0]?.id === 'sess-2-e1');
    failAgent(new Response('down', { status: 500 }));
    await aTimeout(50);
    expect(el.shadowRoot!.querySelector('[data-testid="talk-error"]')).to.not
      .exist;
    el.remove();
  });

  it('fetches independent lightweight identity and sessions', async () => {
    const el = await mount();
    const agentCalls = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/api/v1/agents/agent-1'));
    expect(agentCalls).to.have.length(2);
    expect(
      agentCalls.every((url) => url.includes('lightweight=true'))
    ).to.equal(true);
    expect(agentCalls.some((url) => url.includes('include=sessions'))).to.equal(
      true
    );
    el.remove();
  });

  it('sending into an ended session is blocked and offers switch or new', async () => {
    sessions = [
      { ...SESSION, ended_at: '2026-09-03T10:40:00Z', is_active_now: false },
      OTHER,
    ];
    const el = await mount('?session=sess-1');
    await typeAndSend(el, 'are you there?');
    const guard = await waitUntil(
      () =>
        composer(el).shadowRoot!.querySelector(
          '[data-testid="ended-session-guard"]'
        ),
      'no ended-session guard'
    ).then(() =>
      composer(el).shadowRoot!.querySelector(
        '[data-testid="ended-session-guard"]'
      )
    );
    expect(controlBodies()).to.have.length(0);
    expect(guard!.textContent).to.contain('This session has ended');
    const switchButton = guard!.querySelector(
      '[data-testid="ended-switch"]'
    ) as HTMLElement;
    expect(switchButton.textContent).to.contain('Fix the flaky login test');
    expect(guard!.querySelector('[data-testid="ended-new"]')).to.exist;
    switchButton.click();
    await waitUntil(() => chat(el).sessionId === 'sess-2');
    el.remove();
  });
});

describe('agent-talk-view live reply', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/gateway-events')) {
        return jsonResponse({ logs: [], pagination: { has_more: false } });
      }
      if (url.includes('/activity')) return jsonResponse({ items: [] });
      if (url.includes('/approval-requests')) return jsonResponse([]);
      if (url.includes('/api/v1/agents/agent-1')) {
        return jsonResponse({ agent: AGENT, sessions: [SESSION] });
      }
      return new Response('{}', { status: 200 });
    });
  });

  afterEach(() => sinon.restore());

  const transcriptReads = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/gateway-events'))
      .length;

  function progress(
    payload: Record<string, unknown>,
    runtimeSessionId = 'sess-1'
  ) {
    return {
      type: 'managed_agent_session_progress',
      topic: 'session_progress',
      managed_agent_id: 'agent-1',
      runtime_session_id: runtimeSessionId,
      payload,
    };
  }

  function liveReply(el: AgentTalkView): string | null {
    const chat = el.shadowRoot!.querySelector('session-chat-view')!;
    const bubble = chat.shadowRoot!.querySelector(
      '[data-testid="live-reply"] .bubble-text'
    );
    return bubble ? (bubble.textContent ?? '').trim() : null;
  }

  async function mount(): Promise<AgentTalkView> {
    const el = document.createElement('agent-talk-view') as AgentTalkView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    document.body.append(el);
    await waitUntil(() => transcriptReads() > 0);
    await aTimeout(0);
    return el;
  }

  it('a delta for the open session appends without refetch', async () => {
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(
      progress({ kind: 'turn_started', turn_id: 't1', seq: 1 })
    );
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: 'Hello',
        seq: 2,
      })
    );
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: ' world',
        seq: 3,
      })
    );
    await el.updateComplete;
    await waitUntil(() => liveReply(el) === 'Hello world');
    await aTimeout(1400);
    expect(transcriptReads()).to.equal(before);
    el.remove();
  });

  it('a delta for another session is ignored', async () => {
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(
      progress(
        {
          kind: 'assistant_delta',
          turn_id: 't1',
          item_id: 'm1',
          delta: 'not yours',
          seq: 1,
        },
        'sess-other'
      )
    );
    await aTimeout(1400);
    expect(liveReply(el)).to.equal(null);
    expect(transcriptReads()).to.equal(before);
    el.remove();
  });

  it('refetches on a sequence gap instead of trusting the live text', async () => {
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: 'A',
        seq: 4,
      })
    );
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: 'C',
        seq: 6,
      })
    );
    await waitUntil(() => transcriptReads() > before, undefined, {
      timeout: 3000,
    });
    el.remove();
  });

  it('drops the live bubble on reconnect, when a turn end may have been missed', async () => {
    const listeners: Array<(state: ConnectionState) => void> = [];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => undefined);
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTED);
    sinon.stub(unifiedWebSocketManager, 'onStateChange').callsFake((cb) => {
      listeners.push(cb as (state: ConnectionState) => void);
      return () => undefined;
    });
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    const el = await mount();
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: 'Half',
        seq: 1,
      })
    );
    await waitUntil(() => liveReply(el) === 'Half');
    const before = transcriptReads();
    listeners.forEach((listener) => listener(ConnectionState.DISCONNECTED));
    listeners.forEach((listener) => listener(ConnectionState.CONNECTED));
    await waitUntil(() => liveReply(el) === null);
    await waitUntil(() => transcriptReads() > before);
    el.remove();
  });

  it('reads the stored reply when the turn ends and drops the live bubble', async () => {
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(
      progress({
        kind: 'assistant_delta',
        turn_id: 't1',
        item_id: 'm1',
        delta: 'Done',
        seq: 1,
      })
    );
    await waitUntil(() => liveReply(el) === 'Done');
    el.receiveSessionProgress(
      progress({ kind: 'turn_completed', turn_id: 't1', seq: 2 })
    );
    await waitUntil(() => transcriptReads() > before, undefined, {
      timeout: 3000,
    });
    await waitUntil(() => liveReply(el) === null);
    el.remove();
  });

  it('resumes from the last seq on a gap instead of refetching', async () => {
    fetchStub
      .withArgs(sinon.match(/sess-1\/progress\?after_seq=2$/))
      .callsFake(async () =>
        jsonResponse({
          events: [
            { kind: 'assistant_delta', item_id: 'm1', delta: ' there', seq: 3 },
          ],
          latest_seq: 4,
        })
      );
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(progress({ kind: 'turn_started', seq: 1 }));
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: 'Hi', seq: 2 })
    );
    // seq 3 was lost; 4 arrives first and triggers the resume.
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: '!', seq: 4 })
    );
    await waitUntil(() => liveReply(el) === 'Hi there');
    // 4 is now known through latest_seq; a replayed copy is ignored.
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: '!', seq: 4 })
    );
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: '?', seq: 5 })
    );
    await waitUntil(() => liveReply(el) === 'Hi there?');
    expect(transcriptReads()).to.equal(before);
    el.remove();
  });

  it('reloads the thread when the resume window has passed', async () => {
    fetchStub
      .withArgs(sinon.match(/\/progress\?after_seq=/))
      .callsFake(async () =>
        jsonResponse({ events: [], latest_seq: 900, reset: true })
      );
    const el = await mount();
    const before = transcriptReads();
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: 'A', seq: 1 })
    );
    el.receiveSessionProgress(
      progress({ kind: 'assistant_delta', item_id: 'm1', delta: 'Z', seq: 50 })
    );
    await waitUntil(() => transcriptReads() > before, 'thread not reloaded', {
      timeout: 4000,
    });
    el.remove();
  });

  it('renders a file_edit event as a collapsible diff', async () => {
    const el = await mount();
    el.receiveSessionProgress(progress({ kind: 'turn_started', seq: 1 }));
    el.receiveSessionProgress(
      progress({
        kind: 'file_edit',
        path: 'src/app.ts',
        diff: '@@ -1,2 +1,2 @@\n-const a = 1;\n+const a = 2;\n keep();\n',
        seq: 2,
      })
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector(
        '[data-testid="talk-live-edits"] talk-diff-view'
      )
    );
    const diff = el.shadowRoot!.querySelector('talk-diff-view')!;
    await (diff as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const file = diff.shadowRoot!.querySelector('[data-testid="diff-file"]')!;
    expect(file.textContent).to.contain('src/app.ts');
    expect(file.querySelectorAll('[data-kind="add"]')).to.have.length(1);
    expect(file.querySelectorAll('[data-kind="del"]')).to.have.length(1);
    // A new turn starts with no edits on screen.
    el.receiveSessionProgress(progress({ kind: 'turn_started', seq: 3 }));
    await waitUntil(
      () => !el.shadowRoot!.querySelector('[data-testid="talk-live-edits"]')
    );
    el.remove();
  });

  it('passes a running turn to the composer so Stop is enabled', async () => {
    const el = await mount();
    const composer = () =>
      el.shadowRoot!.querySelector('talk-composer') as unknown as {
        turnRunning: boolean;
      };
    el.receiveSessionProgress(progress({ kind: 'turn_started', seq: 1 }));
    await waitUntil(() => composer().turnRunning === true);
    el.receiveSessionProgress(progress({ kind: 'turn_completed', seq: 2 }));
    await waitUntil(() => composer().turnRunning === false);
    el.remove();
  });
});
