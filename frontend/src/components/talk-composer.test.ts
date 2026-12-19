import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './talk-composer';
import type { TalkComposer } from './talk-composer';
import type { ManagedAgentSummary } from '../types';
import {
  FakeRecognition,
  installFakeRecognition,
  FakeMediaRecorder,
  installFakeRecorder,
  removeRecognition,
} from '../utils/test-speech';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { browserSpeechConsent } from '../utils/speech-capture';

function agent(overrides: Partial<ManagedAgentSummary> = {}) {
  return {
    id: 'agent-1',
    display_name: 'Hermes',
    agent_kind: 'hermes',
    session_source_type: 'hermes',
    control_state: 'plugin_connected',
    control_enabled: true,
    control_online: true,
    control_capabilities: ['send_text_prompt'],
    control_session_mode: 'remote',
    ...overrides,
  } as ManagedAgentSummary;
}

async function mount(value: ManagedAgentSummary | null): Promise<TalkComposer> {
  const el = await fixture<TalkComposer>(
    html`<talk-composer .agent=${value} sessionId="sess-1"></talk-composer>`
  );
  await el.updateComplete;
  return el;
}

function textarea(el: TalkComposer): HTMLElement & {
  value: string;
  disabled: boolean;
} {
  return el.shadowRoot!.querySelector(
    '[data-testid="composer-input"]'
  ) as never;
}

/** Shoelace fetches its icon SVGs, so only control calls count as "sent". */
function controlCalls(fetchStub: sinon.SinonStub): sinon.SinonSpyCall[] {
  return fetchStub
    .getCalls()
    .filter((call) => String(call.args[0]).includes('/control/'));
}

describe('talk-composer', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    sinon.restore();
  });

  it('enables the box when Agent Control is connected', async () => {
    const el = await mount(agent());
    expect(textarea(el).disabled).to.be.false;
    expect(el.shadowRoot!.textContent).to.contain('Enter sends');
    expect(el.shadowRoot!.querySelector('.install-command')).to.not.exist;
  });

  it('grows the box with its text, caps it and shrinks it when cleared', async () => {
    const el = await mount(agent());
    const field = textarea(el);
    const inner = (): HTMLTextAreaElement =>
      field.shadowRoot!.querySelector('textarea')!;
    const frame = (): Promise<void> =>
      new Promise((resolve) => requestAnimationFrame(() => resolve()));
    await frame();
    const empty = inner().getBoundingClientRect().height;
    (el as unknown as { setMessage(text: string): void }).setMessage(
      Array.from({ length: 6 }, (_, i) => `line ${i}`).join('\n')
    );
    await el.updateComplete;
    await frame();
    await frame();
    const grown = inner().getBoundingClientRect().height;
    expect(grown).to.be.greaterThan(empty);
    (el as unknown as { setMessage(text: string): void }).setMessage(
      Array.from({ length: 400 }, (_, i) => `line ${i}`).join('\n')
    );
    await el.updateComplete;
    await frame();
    await frame();
    expect(inner().getBoundingClientRect().height).to.be.at.most(
      Math.ceil(window.innerHeight * 0.3) + 1
    );
    (el as unknown as { setMessage(text: string): void }).setMessage('');
    await el.updateComplete;
    await frame();
    await frame();
    expect(inner().getBoundingClientRect().height).to.be.closeTo(empty, 1);
  });

  it('offers the install command when the plugin is not connected', async () => {
    const el = await mount(
      agent({
        control_state: 'install_pending',
        control_enabled: false,
        control_online: false,
      })
    );
    expect(textarea(el).disabled).to.be.true;
    expect(textarea(el).getAttribute('placeholder')).to.equal(
      'Install Agent Control to talk to Hermes'
    );
    const command = el.shadowRoot!.querySelector('.install-command code');
    expect(command!.textContent).to.equal(
      "preloop agents install-plugin 'Hermes'"
    );
    const link = el.shadowRoot!.querySelector('a[href]') as HTMLAnchorElement;
    expect(link.href).to.contain('docs.preloop.ai');
  });

  it('says nothing to install for an unsupported agent kind', async () => {
    const el = await mount(
      agent({
        agent_kind: 'claude_desktop',
        session_source_type: 'claude_desktop',
        control_state: 'unsupported',
        control_enabled: false,
        control_online: false,
        control_capabilities: [],
      })
    );
    expect(textarea(el).disabled).to.be.true;
    expect(textarea(el).getAttribute('placeholder')).to.contain(
      'Agent Control is not available for'
    );
    expect(el.shadowRoot!.querySelector('.install-command')).to.not.exist;
  });

  it('sends on Enter and adds a newline on Shift+Enter', async () => {
    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered', published: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await mount(agent());
    const input = textarea(el);
    input.value = 'ship it';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;

    input.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Enter',
        shiftKey: true,
        bubbles: true,
      })
    );
    await el.updateComplete;
    expect(controlCalls(fetchStub), 'Shift+Enter must not send').to.be.empty;

    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => controlCalls(fetchStub).length > 0);
    const [url, init] = controlCalls(fetchStub)[0].args;
    // A follow-up is always a prompt (remote-control-api §2).
    expect(url).to.contain('/agents/agent-1/control/prompts');
    expect(JSON.parse(init.body).message).to.equal('ship it');
  });

  it('attributes the turn to the entry point it was given', async () => {
    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered', published: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent()}
        sessionId="sess-1"
        sourceContext="dashboard-active-agents"
      ></talk-composer>`
    );
    await el.updateComplete;
    const input = textarea(el);
    input.value = 'status?';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );

    await waitUntil(() => controlCalls(fetchStub).length > 0);
    const [, init] = controlCalls(fetchStub)[0].args;
    expect(JSON.parse(init.body).metadata).to.deep.equal({
      source: 'preloop_console',
      requested_from: 'dashboard-active-agents',
    });
  });

  it('shows the turn optimistically and offers Retry when it fails', async () => {
    fetchStub.resolves(new Response('nope', { status: 500 }));
    const el = await mount(agent());
    const pendingEvents: number[] = [];
    el.addEventListener('talk-pending-changed', (event) => {
      pendingEvents.push(
        (event as CustomEvent<{ pending: unknown[] }>).detail.pending.length
      );
    });

    const input = textarea(el);
    input.value = 'deploy';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    (
      el.shadowRoot!.querySelector(
        '[data-testid="composer-send"]'
      ) as HTMLElement
    ).click();

    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    expect(pendingEvents[0]).to.equal(1);
    expect(el.pendingMessages[0].text).to.equal('deploy');
    expect(textarea(el).value, 'the box empties as the turn leaves').to.equal(
      ''
    );

    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered', published: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await el.retry(el.pendingMessages[0].id);
    expect(el.pendingMessages[0].state).to.equal('sent');
    expect(controlCalls(fetchStub)).to.have.length(2);
  });

  it('takes the session over before sending when it is running locally', async () => {
    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered', published: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await mount(agent({ control_session_mode: 'local' }));
    const input = textarea(el);
    input.value = 'stop';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );

    await waitUntil(() => controlCalls(fetchStub).length === 2);
    expect(controlCalls(fetchStub)[0].args[0]).to.contain('/control/takeover');
    expect(controlCalls(fetchStub)[1].args[0]).to.contain('/control/prompts');
  });

  it('uses the active harness session without requesting a new process', async () => {
    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await mount(
      agent({
        agent_kind: 'pi',
        supports_new_session: false,
        supports_voice: false,
        supports_interrupt: true,
      })
    );
    el.sessionId = null;
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain('Stop');
    expect(el.shadowRoot!.textContent).not.to.contain('Release');
    const input = textarea(el);
    input.value = 'continue';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => controlCalls(fetchStub).length === 1);
    const body = JSON.parse(controlCalls(fetchStub)[0].args[1].body);
    expect(body.start_new_session).to.equal(false);
  });

  it('never releases the session on its own', async () => {
    fetchStub.resolves(
      new Response(JSON.stringify({ status: 'delivered', published: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await mount(agent({ control_session_mode: 'local' }));
    const input = textarea(el);
    input.value = 'keep going';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );

    await waitUntil(() => controlCalls(fetchStub).length === 2);
    const calls = controlCalls(fetchStub).map((call) => String(call.args[0]));
    expect(calls.some((url) => url.includes('/control/release'))).to.be.false;
  });
});

describe('talk-composer session scoping', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    sinon.restore();
  });

  function ok(): Response {
    return new Response(
      JSON.stringify({ status: 'delivered', command_id: 'cmd-1' }),
      { status: 200, headers: { 'Content-Type': 'application/json' } }
    );
  }

  async function type(el: TalkComposer, text: string): Promise<void> {
    const input = textarea(el);
    input.value = text;
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
  }

  function commandBodies(): Array<Record<string, unknown>> {
    return controlCalls(fetchStub)
      .filter((call) =>
        /\/control\/(commands|prompts)$/.test(String(call.args[0]))
      )
      .map((call) => JSON.parse(call.args[1].body));
  }

  it('delivers to the session the message was typed in even if sessionId changes during takeover', async () => {
    let releaseTakeover: (response: Response) => void = () => undefined;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).includes('/control/takeover')) {
        return new Promise<Response>((resolve) => (releaseTakeover = resolve));
      }
      return ok();
    });
    const el = await mount(agent({ control_session_mode: 'local' }));
    await type(el, 'for sess-1');
    await waitUntil(() => controlCalls(fetchStub).length === 1);
    el.sessionId = 'sess-2';
    await el.updateComplete;
    releaseTakeover(ok());
    await waitUntil(() => commandBodies().length === 1);
    expect(commandBodies()[0].target_session_id).to.equal('sess-1');
    const takeover = JSON.parse(controlCalls(fetchStub)[0].args[1].body);
    expect(takeover.target_session_id).to.equal('sess-1');
  });

  it('retry targets the original session', async () => {
    fetchStub.resolves(new Response('nope', { status: 500 }));
    const el = await mount(agent());
    await type(el, 'retry me');
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    el.sessionId = 'sess-2';
    await el.updateComplete;
    fetchStub.callsFake(async () => ok());
    await el.retry(el.pendingMessages[0].id);
    const bodies = commandBodies();
    expect(bodies.at(-1)!.target_session_id).to.equal('sess-1');
    expect(bodies.at(-1)!.start_new_session).to.equal(false);
  });

  it("only the current session's pending items are emitted", async () => {
    fetchStub.resolves(new Response('nope', { status: 500 }));
    const el = await mount(agent());
    const emitted: Array<Array<{ id: string }>> = [];
    el.addEventListener('talk-pending-changed', (event) => {
      emitted.push(
        (event as CustomEvent<{ pending: Array<{ id: string }> }>).detail
          .pending
      );
    });
    await type(el, 'only in sess-1');
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    expect(emitted.at(-1)).to.have.length(1);

    el.sessionId = 'sess-2';
    await el.updateComplete;
    expect(emitted.at(-1), 'sess-2 shows nothing from sess-1').to.have.length(
      0
    );

    el.sessionId = 'sess-1';
    await el.updateComplete;
    expect(emitted.at(-1)).to.have.length(1);
  });

  it('keeps a sent turn until the server echoes its command id', async () => {
    fetchStub.callsFake(async () => ok());
    const el = await mount(agent());
    await type(el, 'echo me');
    await waitUntil(() => el.pendingMessages[0]?.state === 'sent');
    el.clearSentPending(new Set(['cmd-other']));
    expect(el.pendingMessages, 'not echoed yet').to.have.length(1);
    el.clearSentPending(new Set(['cmd-1']));
    expect(el.pendingMessages).to.have.length(0);
  });
});

describe('talk-composer per-session routing', () => {
  let fetchStub: sinon.SinonStub;

  function json(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function terminalControl(): Record<string, unknown> {
    return {
      runtime_session_id: 'sess-1',
      mode: 'note',
      reason_code: 'terminal_session',
      reason: 'this session runs in a terminal that Preloop cannot type into',
      delivery: 'note',
      send_path: null,
      managed_agent_id: 'agent-1',
      agent_name: 'Hermes',
      agent_kind: 'claude_code',
    };
  }

  /** Route by URL: the control read, the note POST, and commands. */
  function route(control: Record<string, unknown> | null): void {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/runtime-sessions/') && url.endsWith('/control')) {
        return control ? json(control) : json({ detail: 'boom' }, 500);
      }
      if (url.endsWith('/api/v1/operator-notes')) {
        return json({ note_id: 'note-1', state: 'pending' }, 201);
      }
      if (url.includes('/control/release'))
        return json({
          command_id: 'release',
          receipt: {
            command_id: 'release',
            target_session_id: 'sess-1',
            action: 'release',
            state: 'confirmed',
          },
        });
      if (url.includes('/control/')) {
        return json({ status: 'delivered', published: true });
      }
      return new Response('', { status: 200 });
    });
  }

  async function mountRouted(
    options: { idle?: boolean; loadFailed?: boolean } = {}
  ): Promise<TalkComposer> {
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({
          control_capabilities: ['send_text_prompt', 'release'],
          supports_interrupt: true,
        } as Partial<ManagedAgentSummary>)}
        sessionId="sess-1"
        .sessionIdle=${Boolean(options.idle)}
        .sessionLoadFailed=${Boolean(options.loadFailed)}
      ></talk-composer>`
    );
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).endsWith('/sess-1/control')),
      'control mode not read'
    );
    if (options.loadFailed) {
      await new Promise((resolve) => setTimeout(resolve, 50));
    } else {
      await waitUntil(
        () => el.shadowRoot!.querySelector('[data-testid="composer-mode"]'),
        'mode line never rendered'
      );
    }
    await el.updateComplete;
    return el;
  }

  async function type(el: TalkComposer, text: string): Promise<void> {
    const input = textarea(el);
    input.value = text;
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
  }

  function buttons(el: TalkComposer): string[] {
    return Array.from(el.shadowRoot!.querySelectorAll('sl-button')).map(
      (button) => (button.textContent || '').trim()
    );
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    sinon.restore();
  });

  function noteCalls(): sinon.SinonSpyCall[] {
    return fetchStub
      .getCalls()
      .filter((call) =>
        String(call.args[0]).endsWith('/api/v1/operator-notes')
      );
  }

  function promptCalls(): sinon.SinonSpyCall[] {
    return fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).endsWith('/control/prompts'));
  }

  it('a line on a terminal session is a prompt, never a note', async () => {
    route(terminalControl());
    const el = await mountRouted();

    await type(el, 'use the staging bucket');
    await waitUntil(() => el.pendingMessages[0]?.state === 'sent');

    expect(noteCalls()).to.have.length(0);
    expect(promptCalls()).to.have.length(1);
    const body = JSON.parse(String(promptCalls()[0].args[1].body));
    expect(body).to.include({
      message: 'use the staging bucket',
      target_session_id: 'sess-1',
    });
    expect(el.pendingMessages[0].noteId).to.equal(undefined);
  });

  it('a line typed before the mode is known is a prompt', async () => {
    let releaseControl: () => void = () => {};
    const controlReady = new Promise<void>((resolve) => {
      releaseControl = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/control') && url.includes('/runtime-sessions/')) {
        await controlReady;
        return json(terminalControl());
      }
      if (url.includes('/control/')) {
        return json({ status: 'delivered', published: true });
      }
      return new Response('', { status: 200 });
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer .agent=${agent()} sessionId="sess-1"></talk-composer>`
    );
    await el.updateComplete;
    await type(el, 'early line');
    releaseControl();
    await waitUntil(() => el.pendingMessages[0]?.state === 'sent');
    expect(noteCalls()).to.have.length(0);
    expect(promptCalls()).to.have.length(1);
  });

  it('a refused prompt stays a failed prompt with Retry, not a note', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/control') && url.includes('/runtime-sessions/')) {
        return json({
          ...terminalControl(),
          mode: 'command',
          reason_code: null,
        });
      }
      if (url.includes('/control/')) {
        return json(
          { detail: { code: 'terminal_session', message: 'terminal' } },
          409
        );
      }
      return new Response('', { status: 200 });
    });
    const el = await mountRouted();
    await type(el, 'refused line');
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    expect(noteCalls()).to.have.length(0);
  });

  it('a queued reply shows the queue with its position and cancels it', async () => {
    let queue = [
      {
        command_id: 'cmd-q',
        text: 'after this turn',
        created_at: '2026-12-05T10:00:00Z',
        position: 1,
      },
    ];
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/control') && url.includes('/runtime-sessions/'))
          return json({
            ...terminalControl(),
            mode: 'command',
            reason_code: null,
          });
        if (url.includes('/control/queue/cmd-q') && init?.method === 'DELETE') {
          queue = [];
          return new Response(null, { status: 204 });
        }
        if (url.includes('/control/queue')) return json({ items: queue });
        if (url.endsWith('/control/prompts'))
          return json({
            command_id: 'cmd-q',
            delivery: 'queued',
            queue_position: 1,
          });
        if (url.includes('/control/')) return json({ status: 'delivered' });
        return new Response('', { status: 200 });
      }
    );
    const el = await mountRouted();
    await type(el, 'after this turn');
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="queued-prompt"]'),
      'queue never shown'
    );
    const item = el.shadowRoot!.querySelector('[data-testid="queued-prompt"]')!;
    expect(item.textContent).to.contain('Queued (#1)');
    expect(item.textContent).to.contain('after this turn');
    expect(el.pendingMessages[0].deliveryMessage).to.contain('Queued (#1)');

    (
      el.shadowRoot!.querySelector(
        '[data-testid="queued-cancel"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => !el.shadowRoot!.querySelector('[data-testid="queued-prompt"]'),
      'cancel did not clear the queue'
    );
    expect(el.pendingMessages).to.have.length(0);
  });

  it('never calls a follow-up a note when the session takes prompts', async () => {
    route({
      ...terminalControl(),
      mode: 'command',
      reason_code: null,
      delivery_preview: {
        state: 'note',
        description:
          'This session runs in a terminal Preloop cannot type into; a line is a note.',
      },
    });
    const el = await mountRouted();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="talk-delivery-target"]')
    );
    await el.updateComplete;
    const target = el.shadowRoot!.querySelector(
      '[data-testid="talk-delivery-target"]'
    )!.textContent!;
    expect(target).to.not.contain('note');
    expect(target).to.contain('prompt');
  });

  it('cancels a queued prompt for a bubble that asks (talk-cancel-queued)', async () => {
    route({ ...terminalControl(), mode: 'command', reason_code: null });
    const el = await mountRouted();
    fetchStub.resetHistory();
    await el.cancelQueuedPrompt('cmd-x');
    const deletes = controlCalls(fetchStub).filter(
      (call) => call.args[1]?.method === 'DELETE'
    );
    expect(String(deletes[0].args[0])).to.contain('/control/queue/cmd-x');
  });

  it('still takes a prompt while a turn runs (after Stop it queues, not blocks)', async () => {
    route({ ...terminalControl(), mode: 'command', reason_code: null });
    const el = await mountRouted();
    el.turnRunning = true;
    await el.updateComplete;
    expect(textarea(el).disabled).to.equal(false);
  });

  it('Stop is always visible, enabled only while a turn runs', async () => {
    route({ ...terminalControl(), mode: 'command', reason_code: null });
    const el = await mountRouted();
    const stop = () =>
      el.shadowRoot!.querySelector(
        '[data-testid="composer-stop"]'
      ) as HTMLElement & { disabled: boolean };
    expect(stop(), 'Stop shows with no turn running').to.exist;
    expect(stop().disabled).to.equal(true);

    el.turnRunning = true;
    await el.updateComplete;
    expect(stop().disabled).to.equal(false);
    stop().click();
    await waitUntil(() =>
      controlCalls(fetchStub).some((call) =>
        String(call.args[1]?.body ?? '').includes('"interrupt":true')
      )
    );
  });

  it('a note-mode session still shows Stop (disabled) and no Release', async () => {
    route(terminalControl());
    const el = await mountRouted();
    const stop = el.shadowRoot!.querySelector(
      '[data-testid="composer-stop"]'
    ) as HTMLElement & { disabled: boolean };
    expect(stop.disabled).to.equal(true);
    expect(buttons(el)).to.not.include('Release');
    expect(el.shadowRoot!.textContent).to.not.contain('You have this session');
    expect(el.shadowRoot!.textContent).to.contain('queued as the next prompt');
  });

  it('retry stays a command when the session still takes commands', async () => {
    let commandStatus = 500;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/control') && url.includes('/runtime-sessions/')) {
        return json({
          ...terminalControl(),
          mode: 'command',
          reason_code: null,
        });
      }
      if (url.endsWith('/api/v1/operator-notes')) {
        return json({ note_id: 'never', state: 'pending' }, 201);
      }
      if (url.includes('/control/')) {
        return commandStatus === 200
          ? json({ status: 'delivered', published: true })
          : json({ detail: 'boom' }, commandStatus);
      }
      return new Response('', { status: 200 });
    });
    const el = await mountRouted();
    await type(el, 'retry as command');
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');

    commandStatus = 200;
    await el.retry(el.pendingMessages[0].id);

    expect(el.pendingMessages[0].state).to.equal('sent');
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).endsWith('/api/v1/operator-notes'))
    ).to.equal(false);
  });

  it('no Interrupt or Release for a note-mode session', async () => {
    route(terminalControl());
    const el = await mountRouted();

    expect(buttons(el)).to.not.include('Interrupt');
    expect(buttons(el)).to.not.include('Release');
    expect(el.shadowRoot!.textContent).to.not.contain('You have this session');
  });

  it('no control row when the session failed to load', async () => {
    route(null);
    const el = await mountRouted({ loadFailed: true });

    expect(el.shadowRoot!.querySelector('.control-row')).to.not.exist;
    expect(buttons(el)).to.not.include('Interrupt');
    expect(buttons(el)).to.not.include('Release');
  });

  it('binds one client request id at Enter and resends it on Retry', async () => {
    let fail = true;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/control') && url.includes('/runtime-sessions/'))
        return json({
          ...terminalControl(),
          mode: 'command',
          reason_code: null,
        });
      if (url.endsWith('/control/prompts')) {
        if (fail) return json({ detail: 'Delivery unknown' }, 503);
        return json({ status: 'delivered', published: true, command_id: 'c1' });
      }
      return new Response('', { status: 200 });
    });
    const el = await mountRouted();
    await type(el, 'retry me');
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    fail = false;
    await el.retry(el.pendingMessages[0].id);
    await waitUntil(() => el.pendingMessages[0]?.state === 'sent');
    const ids = promptCalls().map(
      (call) => JSON.parse(String(call.args[1].body)).client_request_id
    );
    expect(ids).to.have.length(2);
    expect(ids[0]).to.match(/^[\da-f]{8}-[\da-f]{4}-4/);
    expect(ids[1]).to.equal(ids[0]);
  });

  describe('Live receipts', () => {
    const receipt = (
      state: string,
      action = 'send_message',
      command_id = 'cmd'
    ) => ({ command_id, action, state, target_session_id: 'sess-1' });
    function setup(options: { local?: boolean; herdr?: boolean } = {}) {
      const posts: Record<string, unknown>[] = [];
      const claims: Record<string, unknown>[] = [];
      const reads: string[] = [];
      const server = {
        queue: () => Promise.resolve(json({ items: [] })),
        cancel: () => Promise.resolve(new Response(null, { status: 204 })),
        lookup: () => Promise.resolve(json(receipt('confirmed'))),
        post: async (): Promise<Response> => {
          throw new TypeError('Synthetic disconnect');
        },
        claim: () =>
          Promise.resolve(
            json({
              command_id: 'claim',
              receipt: receipt('confirmed', 'request_takeover', 'claim'),
            })
          ),
      };
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init: RequestInit) => {
          const url = new URL(String(input), location.origin);
          if (url.pathname.endsWith('/control'))
            return json({
              ...terminalControl(),
              mode: 'command',
              herdr: !!options.herdr,
              reason_code: null,
            });
          if (url.pathname.endsWith('/takeover')) {
            claims.push(JSON.parse(String(init.body)));
            return server.claim();
          }
          if (
            url.pathname.endsWith('/prompts') ||
            url.pathname.endsWith('/voice-transcripts')
          ) {
            posts.push(JSON.parse(String(init.body)));
            return server.post();
          }
          if (url.pathname.endsWith('/queue')) return server.queue();
          if (url.pathname.endsWith('/queue/cmd')) return server.cancel();
          if (url.pathname.includes('/receipts/')) {
            reads.push(String(input));
            return server.lookup();
          }
          return json({ items: [] });
        }
      );
      return {
        server,
        posts,
        claims,
        reads,
        async mount() {
          const el = await fixture<TalkComposer>(
            html`<talk-composer
              docked
              .herdr=${!!options.herdr}
              .agent=${agent({ control_session_mode: options.local ? 'local' : 'remote', control_enabled: !options.herdr })}
              sessionId="sess-1"
            ></talk-composer>`
          );
          await waitUntil(() => !textarea(el).disabled);
          return el;
        },
      };
    }
    const label = (el: TalkComposer) =>
      el.shadowRoot!.querySelector('.receipt')?.textContent?.trim() ?? '';
    const action = (el: TalkComposer) =>
      el.shadowRoot!.querySelector<HTMLElement>('.receipt sl-button')!;
    it('reconciles a lost response by id, preserving uncertainty on a transient read failure', async () => {
      const { server, mount, posts, reads } = setup({
        herdr: true,
        local: true,
      });
      const el = await mount();
      const before = JSON.stringify(sessionStorage);
      await type(el, 'Synthetic input');
      await waitUntil(() => label(el).includes('Check delivery'));
      server.lookup = async () => json({}, 503);
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.include('unconfirmed');
      expect(label(el)).not.to.include('Retry');
      expect(JSON.stringify(sessionStorage)).to.equal(before);
      server.lookup = async () => json(receipt('confirmed'));
      await Promise.all([el.checkDelivery(), el.checkDelivery()]);
      await el.updateComplete;
      expect(label(el)).to.include('Delivery confirmed');
      expect(posts).to.have.length(1);
      expect(reads).to.have.length(2);
      expect(reads[0]).to.contain(posts[0].client_request_id);
      expect(reads[0]).not.to.contain('Synthetic');
    });
    it('requires an explicit retry after a missing receipt and reuses the voice and file binding', async () => {
      const { server, mount, posts, claims } = setup({ local: true });
      const el = await mount();
      const input = textarea(el);
      input.value = 'Example transcript';
      input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
      Object.assign(el, {
        lastInputMode: 'voice_transcript',
        attachments: [{ attachment_id: 'sample' }],
      });
      input.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
      await waitUntil(() => label(el).includes('Check delivery'));
      server.lookup = async () => json(null);
      await el.checkDelivery();
      await el.updateComplete;
      expect(posts).to.have.length(1);
      expect(label(el)).to.include('Retry');
      server.post = async () =>
        json({ command_id: 'cmd', receipt: receipt('queued') });
      action(el).click();
      action(el).click();
      await waitUntil(() => label(el).includes('Queued'));
      expect(claims).to.have.length(1);
      expect(posts).to.have.length(2);
      expect(posts[0]).to.deep.equal(posts[1]);
      expect(posts[1].takeover_command_id).to.equal('claim');
      expect(posts[1].attachment_ids).to.deep.equal(['sample']);
      expect(posts[1].transcript).to.equal('Example transcript');
      server.lookup = async () => json(receipt('cancelled'));
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.include('cancelled');
      expect(action(el)).to.equal(null);
    });
    it('does not send on a denied or dropped takeover, or after a target switch', async () => {
      const { server, mount, posts, claims } = setup({ local: true });
      const el = await mount();
      server.claim = async () => json({ detail: 'Busy' }, 409);
      await type(el, 'Sample');
      await waitUntil(() => label(el).includes('Check control'));
      expect(posts).to.be.empty;
      server.lookup = async () => json(null);
      await el.checkDelivery();
      await el.updateComplete;
      let accept!: (result: Response) => void;
      server.claim = () =>
        new Promise((resolve) => {
          accept = resolve;
        });
      action(el).click();
      await waitUntil(() => claims.length === 2);
      el.sessionId = 'sess-2';
      await el.updateComplete;
      accept(
        json({
          command_id: 'claim',
          receipt: receipt('confirmed', 'request_takeover', 'claim'),
        })
      );
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(label(el)).to.equal('');
      expect(posts).to.be.empty;
    });
    it('keeps malformed reads uncertain and only unlocks an explicit missing record', async () => {
      const { server, mount, posts } = setup();
      const el = await mount();
      await type(el, 'Synthetic');
      await waitUntil(() => label(el).includes('Check delivery'));
      for (const invalid of [
        false,
        {},
        { ...receipt('confirmed'), target_session_id: 'other' },
      ]) {
        server.lookup = async () => json(invalid);
        await el.checkDelivery();
        await el.updateComplete;
        expect(label(el)).to.include('Check delivery');
      }
      server.lookup = async () => json(null);
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.include('Retry');
      el.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="edit-unsent"]'
      )!.click();
      await el.updateComplete;
      expect(textarea(el).value).to.equal('Synthetic');
      expect(posts).to.have.length(1);
    });

    it('waits for the exact pending takeover before submitting the prompt once', async () => {
      const { server, mount, posts, claims, reads } = setup({ local: true });
      const el = await mount();
      server.claim = async () =>
        json({
          command_id: 'claim',
          receipt: receipt('pending', 'request_takeover', 'claim'),
        });
      server.lookup = async () =>
        json(
          receipt(
            reads.length === 1 ? 'pending' : 'confirmed',
            'request_takeover',
            'claim'
          )
        );
      await type(el, 'Synthetic');
      await waitUntil(() => posts.length === 1);
      expect(claims).to.have.length(1);
      expect(posts[0].takeover_command_id).to.equal('claim');
      expect(reads).to.have.length(2);
      expect(
        reads.every((url) => url.includes(String(claims[0].client_request_id)))
      ).to.be.true;
    });

    it('retains a queued prompt through failed reads and reconciles a dropped cancellation', async () => {
      const { server, mount, posts } = setup();
      server.post = async () =>
        json({ command_id: 'cmd', receipt: receipt('queued') });
      server.queue = async () =>
        json({
          items: [{ command_id: 'cmd', position: 1, text: 'Synthetic' }],
        });
      const el = await mount();
      await type(el, 'Synthetic');
      const queued = () =>
        el.shadowRoot!.querySelector('[data-testid="queued-prompt"]');
      await waitUntil(() => queued());
      server.queue = async () => json({}, 503);
      server.cancel = async () => {
        throw new TypeError('Synthetic disconnect');
      };
      await el.cancelQueuedPrompt('cmd');
      await el.updateComplete;
      expect(queued()).to.exist;
      expect(el.lastControlError).to.include('unconfirmed');
      server.lookup = async () => json(receipt('cancelled'));
      server.queue = async () => json({ items: [] });
      await el.checkDelivery();
      await waitUntil(() => !queued());
      expect(label(el)).to.include('cancelled');
      expect(el.lastControlError).to.equal(null);
      expect(posts).to.have.length(1);
    });

    it('restores a refused draft after a release invalidates the claim', async () => {
      const { server, mount, posts } = setup({ local: true });
      const el = await mount();
      server.post = async () =>
        json({ detail: { code: 'control_changed' } }, 409);
      await type(el, 'Synthetic');
      await waitUntil(() => !!el.lastControlError);
      expect(textarea(el).value).to.equal('Synthetic');
      expect(label(el)).to.equal('');
      expect(posts).to.have.length(1);
    });

    it('retains the command id from a partial response even if the lookup has no record', async () => {
      const { server, mount, posts } = setup({ herdr: true });
      const el = await mount();
      server.post = async () => json({ command_id: 'cmd' }, 202);
      server.lookup = async () => json(null);
      await type(el, 'Synthetic');
      await waitUntil(() => label(el).includes('Check delivery'));
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.include('uncertain');
      expect(label(el)).not.to.include('Retry');
      expect(posts).to.have.length(1);
    });

    it('never retries a known command after an uncertain result or revocation', async () => {
      const { server, mount, posts } = setup();
      const el = await mount();
      const lost = sinon.spy();
      el.addEventListener('talk-access-lost', lost);
      await type(el, 'Sample');
      await waitUntil(() => label(el).includes('Check delivery'));
      server.lookup = async () => json(receipt('uncertain'));
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.include('uncertain');
      server.lookup = async () => json({ detail: 'Denied' }, 403);
      await el.checkDelivery();
      await el.updateComplete;
      expect(label(el)).to.equal('');
      expect(lost.calledOnce).to.be.true;
      expect(textarea(el).disabled).to.be.true;
      expect(posts).to.have.length(1);
    });
  });
  it('docked under a case: no Stop or Release in the row, and acknowledged release is reported', async () => {
    route({ ...terminalControl(), mode: 'command', reason_code: null });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        docked
        .agent=${agent({
          control_capabilities: ['send_text_prompt', 'release'],
          supports_interrupt: true,
        } as Partial<ManagedAgentSummary>)}
        sessionId="sess-1"
      ></talk-composer>`
    );
    await waitUntil(() => !textarea(el).disabled);
    expect(
      el.shadowRoot!.querySelector('[data-testid="composer-stop"]')
    ).to.equal(null);
    expect(buttons(el)).not.to.include('Release');
    const changes: string[] = [];
    el.addEventListener('talk-control-changed', (event) =>
      changes.push((event as CustomEvent).detail.kind)
    );
    expect(await el.release()).to.equal(true);
    expect(changes).to.deep.equal(['release']);
    fetchStub.callsFake(async () => json({ detail: 'Release failed' }, 500));
    expect(await el.release()).to.equal(false);
    expect(el.lastControlError).to.be.a('string');
    expect(changes).to.deep.equal(['release']);
  });
});

describe('talk-composer keyboard and slash commands', () => {
  let fetchStub: sinon.SinonStub;

  function json(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function commandControl(sessionId = 'sess-1'): Record<string, unknown> {
    return {
      runtime_session_id: sessionId,
      mode: 'command',
      reason_code: 'harness_session',
      reason: 'Preloop drives this session',
      delivery: 'command',
      send_path: null,
      managed_agent_id: 'agent-1',
      agent_name: 'Hermes',
      agent_kind: 'hermes',
    };
  }

  function route(control: Record<string, unknown>): void {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/runtime-sessions/') && url.endsWith('/control')) {
        const id = url.split('/runtime-sessions/')[1].split('/')[0];
        return json({ ...control, runtime_session_id: id });
      }
      if (url.includes('/control/'))
        return json({ status: 'delivered', published: true });
      return new Response('', { status: 200 });
    });
  }

  async function mount(
    overrides: Partial<ManagedAgentSummary> = {},
    sessionId = 'sess-1'
  ): Promise<TalkComposer> {
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({
          control_capabilities: ['send_text_prompt', 'release'],
          supports_interrupt: true,
          ...overrides,
        } as Partial<ManagedAgentSummary>)}
        sessionId=${sessionId}
      ></talk-composer>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="composer-mode"]'),
      'mode line never rendered'
    );
    await el.updateComplete;
    return el;
  }

  async function setText(el: TalkComposer, text: string): Promise<void> {
    const input = textarea(el);
    input.value = text;
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
  }

  async function press(el: TalkComposer, key: string): Promise<KeyboardEvent> {
    const event = new KeyboardEvent('keydown', {
      key,
      bubbles: true,
      cancelable: true,
    });
    textarea(el).dispatchEvent(event);
    await el.updateComplete;
    return event;
  }

  function commandBodies(): Array<Record<string, unknown>> {
    return fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/control/'))
      .map((call) => JSON.parse(call.args[1].body));
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    sessionStorage.clear();
    fetchStub = sinon.stub(window, 'fetch');
    route(commandControl());
  });

  afterEach(() => {
    sinon.restore();
    sessionStorage.clear();
  });

  it('Esc sends interrupt only when supported', async () => {
    const el = await mount();
    expect(el.shadowRoot!.textContent).to.contain('Esc interrupts');
    const event = await press(el, 'Escape');
    expect(event.defaultPrevented).to.equal(true);
    await waitUntil(() => commandBodies().length === 1);
    expect(commandBodies()[0]).to.include({
      interrupt: true,
      target_session_id: 'sess-1',
    });

    fetchStub.resetHistory();
    const unsupported = await mount({ supports_interrupt: false });
    expect(unsupported.shadowRoot!.textContent).to.not.contain(
      'Esc interrupts'
    );
    const ignored = await press(unsupported, 'Escape');
    expect(ignored.defaultPrevented).to.equal(false);
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(commandBodies()).to.have.length(0);
  });

  it('Esc does not interrupt a session Preloop cannot drive', async () => {
    const el = await mount({ control_session_mode: 'local' });
    const event = await press(el, 'Escape');
    expect(event.defaultPrevented).to.equal(false);
    expect(commandBodies()).to.have.length(0);
  });

  it("Up recalls this session's last prompt only", async () => {
    const el = await mount();
    await setText(el, 'first in one');
    await press(el, 'Enter');
    await setText(el, 'second in one');
    await press(el, 'Enter');
    await waitUntil(() => commandBodies().length === 2);

    await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('second in one');
    await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('first in one');
    await press(el, 'ArrowDown');
    expect(textarea(el).value).to.equal('second in one');
    await press(el, 'ArrowDown');
    expect(textarea(el).value).to.equal('');

    // Another session has its own history, and none yet.
    el.sessionId = 'sess-2';
    await el.updateComplete;
    const up = await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('');
    expect(up.defaultPrevented).to.equal(false);

    // Back on the first session, its prompts are still there.
    el.sessionId = 'sess-1';
    await el.updateComplete;
    await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('second in one');
  });

  it('Up leaves a draft alone', async () => {
    const el = await mount();
    await setText(el, 'sent');
    await press(el, 'Enter');
    await setText(el, 'a draft');
    const event = await press(el, 'ArrowUp');
    expect(event.defaultPrevented).to.equal(false);
    expect(textarea(el).value).to.equal('a draft');
  });

  it('/ opens the command menu with what this session can do', async () => {
    const el = await mount();
    await setText(el, '/');
    const menu = el.shadowRoot!.querySelector('talk-command-menu');
    expect(menu).to.exist;
    // Light DOM inside the composer: the rows are the menu's own children.
    expect(menu!.shadowRoot).to.equal(null);
    const names = Array.from(menu!.querySelectorAll('[data-command]')).map(
      (row) => row.getAttribute('data-command')
    );
    expect(names).to.deep.equal([
      'new',
      'resume',
      'interrupt',
      'release',
      'status',
    ]);

    await setText(el, '/re');
    const filtered = Array.from(
      el.shadowRoot!.querySelectorAll('talk-command-menu [data-command]')
    ).map((row) => row.getAttribute('data-command'));
    expect(filtered).to.deep.equal(['resume', 'release']);
    await press(el, 'ArrowDown');
    expect(
      el
        .shadowRoot!.querySelector('[aria-selected="true"]')
        ?.getAttribute('data-command')
    ).to.equal('release');

    const unsupported = await mount({
      supports_interrupt: false,
      control_capabilities: ['send_text_prompt'],
    });
    await setText(unsupported, '/');
    const rows = Array.from(
      unsupported.shadowRoot!.querySelectorAll(
        'talk-command-menu [data-command]'
      )
    ).map((row) => row.getAttribute('data-command'));
    expect(rows).to.deep.equal(['new', 'resume', 'status']);
  });

  it('/new starts a new session', async () => {
    const el = await mount();
    const asked = sinon.spy();
    el.addEventListener('talk-new-session', asked);
    await setText(el, '/new');
    await press(el, 'Enter');
    expect(asked.calledOnce).to.equal(true);
    expect(textarea(el).value).to.equal('');
    expect(commandBodies()).to.have.length(0);
  });

  it('/resume opens the picker', async () => {
    const el = await mount();
    const asked = sinon.spy();
    el.addEventListener('talk-open-session-picker', asked);
    await setText(el, '/res');
    await press(el, 'Enter');
    expect(asked.calledOnce).to.equal(true);
    expect(commandBodies()).to.have.length(0);
  });

  it('/interrupt and /release drive the session', async () => {
    const el = await mount();
    await setText(el, '/interrupt');
    await press(el, 'Enter');
    await waitUntil(() => commandBodies().length === 1);
    expect(commandBodies()[0]).to.include({ interrupt: true });
    await setText(el, '/release');
    await press(el, 'Enter');
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/control/release'))
    );
  });

  it('/status says where the message would go', async () => {
    const el = await mount();
    await setText(el, '/status');
    await press(el, 'Enter');
    expect(el.shadowRoot!.querySelector('.hint')!.textContent).to.contain(
      'You have this session'
    );
    expect(commandBodies()).to.have.length(0);
  });

  it('Esc closes the menu without interrupting', async () => {
    const el = await mount();
    await setText(el, '/');
    await press(el, 'Escape');
    expect(el.shadowRoot!.querySelector('talk-command-menu')).to.not.exist;
    expect(commandBodies()).to.have.length(0);
  });

  it('unknown slash text is sent as a normal message', async () => {
    const el = await mount();
    await setText(el, '/deploy');
    expect(el.shadowRoot!.querySelector('talk-command-menu')).to.not.exist;
    await press(el, 'Enter');
    await waitUntil(() => commandBodies().length === 1);
    expect(commandBodies()[0].message).to.equal('/deploy');

    await setText(el, '/new please');
    await press(el, 'Enter');
    await waitUntil(() => commandBodies().length === 2);
    expect(commandBodies()[1].message).to.equal('/new please');
  });
  it('an unavailable command is not sent as a message', async () => {
    const el = await mount({ supports_interrupt: false });
    await setText(el, '/interrupt');
    expect(el.shadowRoot!.querySelector('talk-command-menu')).to.not.exist;
    await press(el, 'Enter');
    expect(commandBodies()).to.have.length(0);
    expect(el.shadowRoot!.querySelector('.hint')!.textContent).to.contain(
      '/interrupt is not available'
    );
  });

  it('/resume leaves focus to the picker', async () => {
    const el = await mount();
    const focus = sinon.spy(el, 'focusInput');
    await setText(el, '/resume');
    await press(el, 'Enter');
    expect(focus.called).to.equal(false);
  });

  it("a new session's first prompt is recalled there and nowhere else", async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/runtime-sessions/') && url.endsWith('/control'))
        return json(commandControl());
      if (url.includes('/control/'))
        return json({
          status: 'delivered',
          published: true,
          target_session_id: 'sess-new',
        });
      return new Response('', { status: 200 });
    });
    const el = await mount();
    el.sessionId = null;
    await el.updateComplete;
    await setText(el, 'start fresh');
    await press(el, 'Enter');
    await waitUntil(() => commandBodies().length === 1);
    await waitUntil(() => el.pendingMessages[0]?.state === 'sent');

    // Still starting a session: nothing to recall, no shared bucket.
    const up = await press(el, 'ArrowUp');
    expect(up.defaultPrevented).to.equal(false);
    expect(textarea(el).value).to.equal('');

    el.sessionId = 'sess-new';
    await el.updateComplete;
    await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('start fresh');

    el.sessionId = 'sess-1';
    await el.updateComplete;
    await setText(el, '');
    await press(el, 'ArrowUp');
    expect(textarea(el).value).to.equal('');
  });
});

describe('Hosted composer IME', () => {
  afterEach(() => sinon.restore());

  it('commits composition without sending, then sends the completed text on Enter', async () => {
    const send = sinon.stub().resolves();
    const el = await fixture<TalkComposer>(
      html`<talk-composer .sendMessage=${send}></talk-composer>`
    );
    const input = textarea(el);
    input.value = '日本語';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    const composing = new KeyboardEvent('keydown', {
      key: 'Enter',
      isComposing: true,
      bubbles: true,
      cancelable: true,
    });
    input.dispatchEvent(composing);
    await el.updateComplete;
    expect(send.called).to.equal(false);
    expect(composing.defaultPrevented).to.equal(false);
    expect(input.value).to.equal('日本語');
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => send.calledOnce);
    expect(send.firstCall.args).to.deep.equal(['日本語', 'typed']);
  });

  it('sends reviewed dictation as voice; clearing the field starts a typed draft', async () => {
    const send = sinon.stub().resolves();
    const dictate = sinon.stub().resolves('Pause Review');
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .sendMessage=${send}
        .dictate=${dictate}
      ></talk-composer>`
    );
    const mic = el.shadowRoot!.querySelector(
      '[data-testid="composer-dictate"]'
    ) as HTMLElement;
    mic.click();
    await waitUntil(() => textarea(el).value === 'Pause Review');
    expect(send.called).to.equal(false);
    const input = textarea(el);
    input.value = 'Pause Review now';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => send.calledOnce);
    expect(send.firstCall.args).to.deep.equal(['Pause Review now', 'voice']);
    mic.click();
    await waitUntil(() => textarea(el).value === 'Pause Review');
    input.value = '';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.value = 'typed instead';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => send.calledTwice);
    expect(send.secondCall.args).to.deep.equal(['typed instead', 'typed']);
  });
});

describe('composer target identity and server delivery wording', () => {
  afterEach(() => sinon.restore());
  for (const [state, description] of [
    ['delivered_now', 'Delivered now'],
    ['next_step', "Delivered at the agent's next step"],
    ['resumes_session', 'Resumes this session'],
    ['unavailable', 'Cannot deliver: this process is unavailable'],
  ]) {
    it(`shows the selected session and ${state} exactly as returned`, async () => {
      localStorage.setItem('accessToken', 'synthetic-token');
      sinon.stub(window, 'fetch').callsFake(
        async () =>
          new Response(
            JSON.stringify({
              runtime_session_id: 'sess-1',
              mode: 'note',
              reason: null,
              delivery_preview: { state, description },
            }),
            { status: 200 }
          )
      );
      const el = await mount(agent());
      el.sessionSubject = 'Review the catalog';
      await waitUntil(() =>
        el
          .shadowRoot!.querySelector('[data-testid="talk-delivery-target"]')!
          .textContent!.includes(description)
      );
      const text = el.shadowRoot!.querySelector(
        '[data-testid="talk-delivery-target"]'
      )!.textContent;
      expect(text).to.contain('To: Review the catalog');
      expect(text).to.contain(description);
    });
  }
});

describe('Talk native startup recovery', () => {
  afterEach(() => sinon.restore());

  it('uses command status to bind only the new prompt after a missed start event', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/start-options'))
        return new Response(
          JSON.stringify({
            projects: [],
            recent_directories: ['/tmp/example'],
            capabilities: { start_directory: true, command_session: true },
          })
        );
      if (url.endsWith('/commands/native-command'))
        return new Response(
          JSON.stringify({
            runtime_session_id: 'native-runtime',
            terminal: true,
            delivery_state: 'finished',
          })
        );
      return new Response(
        JSON.stringify({
          command_id: 'native-command',
          runtime_session_id: null,
          target_session_id: null,
        }),
        { status: 202 }
      );
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'claude_code' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    await waitUntil(() => el.workingDirectory === '/tmp/example');
    const input = textarea(el);
    input.value = 'Example new task';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(
      () => el.pendingMessages[0]?.commandId === 'native-command'
    );
    expect(el.pendingMessages[0].targetSessionId).to.equal(null);
    await waitUntil(
      () => el.pendingMessages[0]?.targetSessionId === 'native-runtime',
      'command was not bound',
      { timeout: 5000 }
    );
    expect(el.pendingMessages).to.have.length(1);
    el.remove();
  });

  it('keeps a successful legacy start and asks for a session before a follow-up', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/start-options'))
        return Response.json({
          projects: [],
          recent_directories: ['/tmp/example'],
          capabilities: {},
        });
      if (url.endsWith('/commands/legacy-command'))
        return Response.json({ terminal: true, delivery_state: 'finished' });
      return Response.json({ command_id: 'legacy-command' }, { status: 202 });
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'claude_code' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    const submit = (text: string): void => {
      const input = textarea(el);
      input.value = text;
      input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
      input.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
    };
    submit('First prompt');
    await waitUntil(
      () => el.shadowRoot!.textContent!.includes('Select the session'),
      'legacy start was not acknowledged',
      { timeout: 5500 }
    );
    expect(el.pendingMessages[0].state).to.equal('sent');
    expect(el.workingDirectory).to.equal('');
    submit('Follow-up prompt');
    await el.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).endsWith('/control/commands'))
    ).to.have.length(1);
    expect(textarea(el).value).to.equal('Follow-up prompt');
    el.remove();
  });

  it('fails a finished new-session command that never bound a session', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/start-options'))
        return new Response(
          JSON.stringify({
            projects: [],
            recent_directories: ['/tmp/example'],
            capabilities: { start_directory: true, command_session: true },
          })
        );
      if (url.endsWith('/commands/unbound-command'))
        return new Response(
          JSON.stringify({
            runtime_session_id: null,
            terminal: true,
            delivery_state: 'finished',
          })
        );
      return new Response(
        JSON.stringify({
          command_id: 'unbound-command',
          runtime_session_id: null,
          target_session_id: null,
        }),
        { status: 202 }
      );
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'codex' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    await waitUntil(() => el.workingDirectory === '/tmp/example');
    const input = textarea(el);
    input.value = 'Example new task';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(
      () => el.pendingMessages[0]?.state === 'failed',
      'unbound command stayed starting',
      { timeout: 5000 }
    );
    expect(el.pendingMessages[0].targetSessionId).to.equal(null);
    el.remove();
  });

  it('retains a follow-up draft while its new session is still starting', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) =>
      String(input).endsWith('/start-options')
        ? new Response(
            JSON.stringify({
              projects: [],
              recent_directories: ['/tmp/example'],
              capabilities: { start_directory: true, command_session: true },
            })
          )
        : new Response(
            JSON.stringify({
              command_id: 'starting-command',
              runtime_session_id: null,
              target_session_id: null,
            }),
            { status: 202 }
          )
    );
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'claude_code' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    await waitUntil(() => el.workingDirectory === '/tmp/example');
    const input = textarea(el);
    for (const text of ['Example first task', 'Example follow-up']) {
      input.value = text;
      input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
      input.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
      await el.updateComplete;
      await waitUntil(() => el.pendingMessages[0]?.state === 'sent');
    }
    const sends = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).endsWith('/control/commands'));
    expect(sends).to.have.length(1);
    expect(textarea(el).value).to.equal('Example follow-up');
    el.remove();
  });
});

describe('Talk start options recovery', () => {
  afterEach(() => sinon.restore());

  it('retries a transient options failure before sending a new prompt', async () => {
    localStorage.setItem('accessToken', 'test-token');
    let loads = 0;
    let sends = 0;
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      if (String(input).endsWith('/start-options')) {
        if (++loads === 1) throw new Error('Temporary options failure');
        return new Response(
          JSON.stringify({
            projects: [],
            recent_directories: ['/tmp/recovered'],
            capabilities: { start_directory: true, command_session: true },
          })
        );
      }
      sends++;
      return new Response(JSON.stringify({ command_id: 'recovered-command' }), {
        status: 202,
      });
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'claude_code' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Temporary options failure')
    );
    const input = textarea(el);
    input.value = 'Example task';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => sends === 1, 'start options were not retried');
    expect(loads).to.equal(2);
    expect(el.workingDirectory).to.equal('/tmp/recovered');
    el.remove();
  });

  it('clears choices and directory when switching agent hosts', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      if (String(input).includes('/next-host/'))
        throw new Error('Next host unavailable');
      return new Response(
        JSON.stringify({
          projects: [],
          recent_directories: ['/tmp/previous-host'],
          capabilities: { start_directory: true, command_session: true },
        })
      );
    });
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({ agent_kind: 'claude_code' })}
        .sessionId=${null}
      ></talk-composer>`
    );
    await waitUntil(() => el.workingDirectory === '/tmp/previous-host');
    el.agent = agent({ id: 'next-host', agent_kind: 'claude_code' });
    await el.updateComplete;
    expect(el.workingDirectory).to.equal('');
    const picker = el.shadowRoot!.querySelector(
      'talk-start-picker'
    ) as HTMLElement & { options: unknown };
    expect(picker.options).to.equal(null);
    el.remove();
  });
});

describe('talk-composer remote control parity', () => {
  let fetchStub: sinon.SinonStub;

  function json(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/runtime-sessions/') && url.endsWith('/control'))
        return json({ runtime_session_id: 'sess-1', mode: 'command' });
      if (url.endsWith('/control/attachments'))
        return json({
          attachment_id: 'att-1',
          filename: 'shot.png',
          content_type: 'image/png',
          size: 4,
        });
      if (url.includes('/control/'))
        return json({ command_id: 'cmd-1', delivery: 'immediate' });
      return new Response('', { status: 200 });
    });
  });

  afterEach(() => {
    sinon.restore();
  });

  async function mountWith(
    overrides: Partial<ManagedAgentSummary>
  ): Promise<TalkComposer> {
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent(overrides)}
        sessionId="sess-1"
      ></talk-composer>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="composer-mode"]'),
      'mode line never rendered'
    );
    return el;
  }

  function bodiesTo(suffix: string): Array<Record<string, unknown>> {
    return fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).endsWith(suffix))
      .map((call) =>
        call.args[1]?.body instanceof FormData
          ? {}
          : JSON.parse(String(call.args[1]?.body ?? '{}'))
      );
  }

  it('hides the model and mode pickers without the capability', async () => {
    const el = await mountWith({
      control_models: [{ id: 'm1', label: 'Model one' }],
      control_modes: [{ id: 'plan', label: 'Plan' }],
    });
    expect(el.shadowRoot!.querySelector('[data-testid="composer-model"]')).to
      .not.exist;
    expect(el.shadowRoot!.querySelector('[data-testid="composer-mode-picker"]'))
      .to.not.exist;
  });

  it('sends set_model and set_mode from the pickers', async () => {
    const el = await mountWith({
      control_capabilities: ['send_text_prompt', 'set_model', 'set_mode'],
      control_models: [{ id: 'm1', label: 'Model one' }],
      control_modes: [{ id: 'plan', label: 'Plan' }],
    });
    const model = el.shadowRoot!.querySelector(
      '[data-testid="composer-model"]'
    ) as HTMLElement & { value: string };
    const mode = el.shadowRoot!.querySelector(
      '[data-testid="composer-mode-picker"]'
    ) as HTMLElement & { value: string };
    expect(model).to.exist;
    model.value = 'm1';
    model.dispatchEvent(new CustomEvent('sl-change'));
    mode.value = 'plan';
    mode.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() => bodiesTo('/control/commands').length === 2);
    expect(bodiesTo('/control/commands')).to.deep.equal([
      { type: 'set_model', runtime_session_id: 'sess-1', model: 'm1' },
      { type: 'set_mode', runtime_session_id: 'sess-1', mode: 'plan' },
    ]);
  });

  it('shows the attach button only with an attachment capability', async () => {
    const plain = await mountWith({});
    expect(plain.shadowRoot!.querySelector('[data-testid="composer-attach"]'))
      .to.not.exist;
    const images = await mountWith({
      control_capabilities: ['send_text_prompt', 'attachments_image'],
    });
    const input = images.shadowRoot!.querySelector(
      '[data-testid="composer-file-input"]'
    ) as HTMLInputElement;
    expect(input.accept).to.contain('image/png');
  });

  it('uploads a file and sends its id with the next prompt', async () => {
    const el = await mountWith({
      control_capabilities: ['send_text_prompt', 'attachments_image'],
    });
    const input = el.shadowRoot!.querySelector(
      '[data-testid="composer-file-input"]'
    ) as HTMLInputElement;
    const transfer = new DataTransfer();
    transfer.items.add(new File(['abcd'], 'shot.png', { type: 'image/png' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('[data-testid="composer-attachments"]'),
      'attachment never listed'
    );

    const box = textarea(el);
    box.value = 'see the screenshot';
    box.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    box.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    await waitUntil(() => bodiesTo('/control/prompts').length === 1);
    expect(bodiesTo('/control/prompts')[0].attachment_ids).to.deep.equal([
      'att-1',
    ]);
    // Cleared once the prompt was delivered, not before.
    await waitUntil(
      () =>
        !el.shadowRoot!.querySelector('[data-testid="composer-attachments"]'),
      'attachments kept after a delivered prompt'
    );
  });

  async function attachOne(el: TalkComposer): Promise<void> {
    const input = el.shadowRoot!.querySelector(
      '[data-testid="composer-file-input"]'
    ) as HTMLInputElement;
    const transfer = new DataTransfer();
    transfer.items.add(new File(['abcd'], 'shot.png', { type: 'image/png' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
    await waitUntil(
      () =>
        el.shadowRoot!.querySelector('[data-testid="composer-attachments"]'),
      'attachment never listed'
    );
  }

  async function submit(el: TalkComposer, text: string): Promise<void> {
    const box = textarea(el);
    box.value = text;
    box.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await el.updateComplete;
    box.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
  }

  it('sends attachment ids with the first prompt of a new session', async () => {
    const el = await fixture<TalkComposer>(
      html`<talk-composer
        .agent=${agent({
          control_capabilities: ['send_text_prompt', 'attachments_image'],
        })}
      ></talk-composer>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="composer-attach"]'),
      'attach button never rendered'
    );
    await attachOne(el);
    await submit(el, 'start with this screenshot');
    await waitUntil(() => bodiesTo('/control/commands').length === 1);
    expect(bodiesTo('/control/commands')[0].attachment_ids).to.deep.equal([
      'att-1',
    ]);
  });

  it('resends the attachments of a failed prompt on retry', async () => {
    const el = await mountWith({
      control_capabilities: ['send_text_prompt', 'attachments_image'],
    });
    await attachOne(el);
    let fail = true;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/runtime-sessions/') && url.endsWith('/control'))
        return json({ runtime_session_id: 'sess-1', mode: 'command' });
      if (url.endsWith('/control/prompts'))
        return fail
          ? json({ detail: 'agent unavailable' }, 503)
          : json({ command_id: 'cmd-2', delivery: 'immediate' }, 202);
      return json({ items: [] });
    });
    await submit(el, 'see the screenshot');
    await waitUntil(() => bodiesTo('/control/prompts').length === 1);
    await waitUntil(() => el.pendingMessages[0]?.state === 'failed');
    await el.updateComplete;
    // The failed turn owns its files; they are not left for the next line.
    expect(el.shadowRoot!.querySelector('[data-testid="composer-attachments"]'))
      .to.not.exist;
    fail = false;
    const failed = (el as unknown as { pending: Array<{ id: string }> })
      .pending[0];
    await el.retry(failed.id);
    const bodies = bodiesTo('/control/prompts');
    expect(bodies.length).to.equal(2);
    expect(bodies[1].attachment_ids).to.deep.equal(['att-1']);
  });

  it('rejects a non-image when the agent takes images only', async () => {
    const el = await mountWith({
      control_capabilities: ['send_text_prompt', 'attachments_image'],
    });
    const input = el.shadowRoot!.querySelector(
      '[data-testid="composer-file-input"]'
    ) as HTMLInputElement;
    const transfer = new DataTransfer();
    transfer.items.add(new File(['x'], 'notes.txt', { type: 'text/plain' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
    await waitUntil(() => el.shadowRoot!.querySelector('.error'));
    expect(el.shadowRoot!.querySelector('.error')!.textContent).to.contain(
      'images only'
    );
    expect(bodiesTo('/control/attachments')).to.have.length(0);
  });

  it('shows one offline state that says the message is sent on reconnect', async () => {
    const el = await mountWith({
      control_online: false,
      control_offline_reason: 'sidecar_stopped',
      control_session_mode: 'offline',
    });
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="composer-mode"]')
    );
    const text = el.shadowRoot!.textContent ?? '';
    // Exactly once: not again in the "To:" delivery line.
    expect(
      text.split('Your message is sent when Hermes reconnects.')
    ).to.have.length(2);
    // No second banner restating the same fact.
    expect(
      el.shadowRoot!.querySelector('[data-testid="composer-offline-reason"]')
    ).to.not.exist;
    expect(text).to.not.contain('queued for the agent');
  });

  it('says what to do when an offline agent cannot queue', async () => {
    const el = await mountWith({
      control_online: false,
      control_offline_reason: 'not_installed',
      control_session_mode: 'offline',
    });
    const mode = await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="composer-mode"]')
    ).then(() =>
      el.shadowRoot!.querySelector('[data-testid="composer-mode"]')!
    );
    // One line, and no promise of delivery the agent cannot keep.
    expect(mode.textContent).to.contain('Install the plugin');
    const text = el.shadowRoot!.textContent ?? '';
    expect(text).to.not.contain('reconnects');
    expect(text.split('Install the plugin')).to.have.length(2);
  });

  it('shows a thumbnail of a picked image and revokes it on remove', async () => {
    const revoke = sinon.spy(URL, 'revokeObjectURL');
    const el = await mountWith({
      control_capabilities: ['send_text_prompt', 'attachments_image'],
    });
    await attachOne(el);
    const thumb = el.shadowRoot!.querySelector(
      '[data-testid="attachment-thumb"]'
    ) as HTMLImageElement;
    expect(thumb).to.exist;
    expect(thumb.alt).to.equal('shot.png');
    expect(thumb.src).to.match(/^blob:/);
    (
      el.shadowRoot!.querySelector('.attachment sl-icon-button') as HTMLElement
    ).click();
    await el.updateComplete;
    expect(revoke.calledWith(thumb.src)).to.equal(true);
  });

  describe('voice', () => {
    /** On-device recognition, as the composer requires for the browser path. */
    class LocalRecognition extends FakeRecognition {
      get processLocally(): boolean {
        return true;
      }
      set processLocally(_on: boolean) {}
    }
    let restoreRecognition: () => void;
    let recorder: ReturnType<typeof installFakeRecorder>;
    const uploads = (): sinon.SinonSpyCall[] =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/audio/'));
    const mic = (el: TalkComposer): HTMLElement =>
      el.shadowRoot!.querySelector('[data-testid="composer-mic"]')!;
    const byId = (el: TalkComposer, id: string): HTMLElement | null =>
      el.shadowRoot!.querySelector(`[data-testid="${id}"]`);
    const shown = (el: TalkComposer): string =>
      el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    const message = (el: TalkComposer): string =>
      (el as unknown as { message: string }).message;
    const type = async (el: TalkComposer, text: string): Promise<void> => {
      (el as unknown as { setMessage(text: string): void }).setMessage(text);
      await el.updateComplete;
    };
    let cache: ConsoleReadCache;
    const signIn = (permissions: string[] | null): void => {
      cache = new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        accessRevision: '1',
      } as ConstructorParameters<typeof ConsoleReadCache>[0]);
      setConsoleSession({ enabled: true, permissions, cache });
    };
    const hideTab = (state: 'hidden' | 'visible'): void => {
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        get: () => state,
      });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    beforeEach(() => {
      signIn(null);
      // The browser-speech explanation was accepted; one test checks it.
      browserSpeechConsent.give();
      restoreRecognition = installFakeRecognition();
      (window as unknown as Record<string, unknown>).SpeechRecognition =
        LocalRecognition;
      recorder = installFakeRecorder();
      fetchStub.callsFake(async (input: RequestInfo | URL) =>
        String(input).includes('/audio/transcriptions')
          ? new Response(JSON.stringify({ text: 'from the server' }), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            })
          : new Response('{}', { status: 404 })
      );
    });
    afterEach(() => {
      recorder.restore();
      restoreRecognition();
      browserSpeechConsent.reset();
      setConsoleSession(null);
      Reflect.deleteProperty(document, 'visibilityState');
    });

    /** Text order in the composer: what comes first on screen. */
    const before = (el: TalkComposer, a: string, b: Element): boolean => {
      const first = [...el.shadowRoot!.querySelectorAll('*')].find(
        (node) => node.textContent?.includes(a) && !node.children.length
      )!;
      return Boolean(
        first.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING
      );
    };

    it('explains browser transcription before the first capture', async () => {
      browserSpeechConsent.reset();
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      await el.updateComplete;
      expect(FakeRecognition.instances).to.have.length(0);
      expect(shown(el)).to.contain('Your browser turns your speech into text');
      expect(shown(el)).not.to.match(/stays on (this|your) device|no audio/i);
      byId(el, 'composer-voice-type')!.click();
      await el.updateComplete;
      expect(FakeRecognition.instances).to.have.length(0);
      expect(message(el)).to.equal('typed');
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-browser')!.click();
      await el.updateComplete;
      expect(FakeRecognition.instances).to.have.length(1);
      expect(shown(el)).to.contain('Allow the microphone');
    });

    it('puts the reason first, then the offer, both above the field', async () => {
      const el = await mount(agent());
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      const field = byId(el, 'composer-input')!;
      const offer = byId(el, 'composer-voice-server')!;
      expect(before(el, 'speech service could not be reached', offer)).to.be
        .true;
      expect(
        offer.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING
      ).to.be.ok;
      expect(byId(el, 'composer-voice-reason')!.getAttribute('role')).to.equal(
        'alert'
      );
    });

    it('offers the server path only with access to the speech model', async () => {
      signIn(['view_agents']);
      const el = await mount(agent());
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      expect(shown(el)).to.contain('speech service could not be reached');
      expect(Boolean(byId(el, 'composer-voice-server'))).to.be.false;
      restoreRecognition();
      restoreRecognition = removeRecognition();
      const bare = await mount(agent());
      expect(mic(bare)).to.be.null;
    });

    it('a permission prompt blur keeps listening; hiding the tab ends it', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      const r = FakeRecognition.last!;
      window.dispatchEvent(new Event('blur'));
      r.allow();
      r.say('and heard', false);
      await el.updateComplete;
      expect(r.aborted).to.equal(0);
      hideTab('hidden');
      await el.updateComplete;
      expect(r.aborted).to.equal(1);
      r.say('late');
      hideTab('visible');
      await el.updateComplete;
      expect(message(el)).to.equal('typed and heard');
      expect(FakeRecognition.instances).to.have.length(1);
      expect(mic(el).getAttribute('aria-pressed')).to.equal('false');
      expect(shown(el)).to.contain('stopped when you left');
      expect(controlCalls(fetchStub)).to.have.length(0);
    });

    it('pagehide while recording releases the microphone and sends nothing', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      await el.updateComplete;
      window.dispatchEvent(new Event('pagehide'));
      window.dispatchEvent(
        new PageTransitionEvent('pageshow', { persisted: true })
      );
      await new Promise((r) => setTimeout(r, 10));
      await el.updateComplete;
      expect(recorder.tracks[0]!.stopped).to.be.true;
      expect(uploads()).to.have.length(0);
      expect(recorder.requests()).to.equal(1);
      expect(message(el)).to.equal('typed');
      expect(shown(el)).to.contain('Nothing was sent');
    });

    it('a recorder that fails to start releases the microphone and sends nothing', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      FakeMediaRecorder.failStart = true;
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => shown(el).includes('Try again, or type instead'));
      expect(recorder.tracks[0]!.stops).to.equal(1);
      expect(FakeMediaRecorder.last!.starts).to.equal(1);
      expect(uploads()).to.have.length(0);
      expect(controlCalls(fetchStub)).to.have.length(0);
      await new Promise((r) => setTimeout(r, 10));
      expect(recorder.requests()).to.equal(1);
      expect(message(el)).to.equal('typed');
      expect(mic(el).getAttribute('aria-pressed')).to.equal('false');
    });

    it('a grant that arrives after leaving opens no recording', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      let grant: (stream: unknown) => void = () => {};
      const track = {
        stopped: false,
        stop() {
          this.stopped = true;
        },
        addEventListener() {},
      };
      (
        navigator.mediaDevices as unknown as Record<string, unknown>
      ).getUserMedia = () => new Promise((resolve) => (grant = resolve));
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await el.updateComplete;
      hideTab('hidden');
      grant({ getTracks: () => [track] });
      await new Promise((r) => setTimeout(r, 10));
      await el.updateComplete;
      expect(track.stopped).to.be.true;
      expect(mic(el).getAttribute('aria-pressed')).to.equal('false');
      expect(uploads()).to.have.length(0);
    });

    it('an account without a speech model says what to do', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      fetchStub.callsFake(
        async () =>
          new Response(JSON.stringify({ detail: 'missing' }), {
            status: 404,
            headers: { 'Content-Type': 'application/json' },
          })
      );
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      await el.updateComplete;
      mic(el).click();
      await waitUntil(() => shown(el).includes('no speech model'));
      expect(shown(el)).to.contain('Models');
      expect(uploads()).to.have.length(1);
      expect(recorder.requests()).to.equal(1);
    });

    it('a changed account scope aborts and keeps the typed draft', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      const r = FakeRecognition.last!;
      r.allow();
      r.say('spoken', false);
      cache.dispose();
      await el.updateComplete;
      expect(r.aborted).to.equal(1);
      r.say('late');
      expect(message(el)).to.equal('typed');
    });

    it('rejects a late browser grant after pagehide without restarting', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      const r = FakeRecognition.last!;
      window.dispatchEvent(new Event('pagehide'));
      r.allow();
      r.say('late');
      r.end();
      await el.updateComplete;
      expect(r.aborted).to.equal(1);
      expect(message(el)).to.equal('typed');
      expect(mic(el).getAttribute('aria-pressed')).to.equal('false');
      expect(recorder.requests()).to.equal(0);
      expect(uploads().length).to.equal(0);
    });

    it('respects manual edits during a drain and when a chosen recording is cancelled', async () => {
      const el = await mount(agent());
      mic(el).click();
      const r = FakeRecognition.last!;
      r.allow();
      r.say('partial', false);
      mic(el).click();
      const edit = (value: string): void => {
        textarea(el).value = value;
        textarea(el).dispatchEvent(new Event('sl-input'));
      };
      edit('edited');
      r.say('late');
      r.end();
      await el.updateComplete;
      expect(message(el)).to.equal('edited');
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => byId(el, 'composer-voice-cancel'));
      edit('edited again');
      byId(el, 'composer-voice-cancel')!.click();
      await el.updateComplete;
      expect(message(el)).to.equal('edited again');
      expect(recorder.tracks[0].stops).to.equal(1);
      expect(uploads().length).to.equal(0);
      expect(controlCalls(fetchStub).length).to.equal(0);
    });

    it('adds spoken words to the typed draft and drains on Stop', async () => {
      const el = await mount(agent());
      await type(el, 'Before merging,');
      mic(el).click();
      await el.updateComplete;
      expect(shown(el)).to.contain('Allow the microphone');
      const r = FakeRecognition.last!;
      r.allow();
      r.say('run the', false);
      await el.updateComplete;
      expect(message(el)).to.equal('Before merging, run the');
      mic(el).click();
      r.say('run the tests');
      r.end();
      await el.updateComplete;
      expect(message(el)).to.equal('Before merging, run the tests');
      expect(controlCalls(fetchStub)).to.have.length(0);
    });

    it('a recognition failure explains it and never records by itself', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      expect(shown(el)).to.contain('speech service could not be reached');
      expect(message(el)).to.equal('typed');
      expect(recorder.requests()).to.equal(0);
      expect(uploads()).to.have.length(0);
      expect(byId(el, 'composer-voice-server')).to.exist;
    });

    it('leaves the classic composer permission flow unchanged', async () => {
      setConsoleSession({ enabled: false, permissions: null, cache });
      const query = sinon.spy(navigator.permissions, 'query');
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      expect(query.called).to.be.false;
      expect(shown(el)).to.contain('Allow the microphone');
      expect(mic(el).getAttribute('variant')).to.equal('danger');
      mic(el).click();
      expect(FakeRecognition.last!.aborted).to.equal(1);
    });

    it('never restores a draft cleared while dictation was starting', async () => {
      FakeRecognition.permission.state = 'granted';
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      await el.updateComplete;
      const r = FakeRecognition.last!;
      // Sending or recalling history can replace the draft without sl-input.
      await type(el, '');
      r.say('late');
      r.end();
      await el.updateComplete;
      expect(message(el)).to.equal('');
      expect(r.aborted).to.equal(1);
      expect(shown(el)).not.to.contain('Waiting for dictation');
    });

    it('allows manual Stop with an unsupported query and respects a denied retry', async () => {
      const query = sinon
        .stub(navigator.permissions, 'query')
        .rejects(new TypeError());
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      expect(shown(el)).to.contain('Waiting for dictation');
      expect(mic(el).getAttribute('variant')).to.equal('default');
      expect(mic(el).getAttribute('aria-label')).to.equal('Stop dictation');
      mic(el).click();
      await el.updateComplete;
      expect(FakeRecognition.last!.aborted).to.equal(1);
      query.restore();
      FakeRecognition.permission.state = 'denied';
      mic(el).click();
      await Promise.resolve();
      await el.updateComplete;
      expect(shown(el)).to.contain('Microphone access is blocked');
      expect(byId(el, 'composer-voice-server')).to.be.null;
      expect(recorder.requests()).to.equal(0);
    });

    it('keeps the mic neutral and recovers when a grant never starts recognition', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      mic(el).click();
      await el.updateComplete;
      FakeRecognition.permission.change('granted');
      window.dispatchEvent(new Event('focus'));
      await el.updateComplete;
      const waiting = shown(el);
      const variant = mic(el).getAttribute('variant');
      const pressed = mic(el).getAttribute('aria-pressed');
      clock.tick(22_300);
      clock.restore();
      await el.updateComplete;
      expect(shown(el)).to.contain('Dictation didn’t start');
      expect(waiting).to.contain('Microphone allowed');
      expect(waiting).not.to.contain('Listening');
      expect(variant).to.equal('default');
      expect(pressed).to.equal('false');
      expect(message(el)).to.equal('typed');
      expect(mic(el).closest('sl-tooltip')!.disabled).to.be.true;
      expect(byId(el, 'composer-voice-server')).to.exist;
      await type(el, 'edited');
      byId(el, 'composer-voice-retry')!.click();
      const retry = FakeRecognition.last!;
      retry.allow();
      await el.updateComplete;
      expect(mic(el).getAttribute('variant')).to.equal('danger');
      retry.say('and spoken');
      retry.end();
      await el.updateComplete;
      expect(message(el)).to.equal('edited and spoken');
      expect(recorder.requests()).to.equal(0);
      expect(uploads()).to.be.empty;
      expect(controlCalls(fetchStub)).to.be.empty;
    });

    for (const reason of ['Stop', 'aborted', 'stall']) {
      it(`recovers from an empty ${reason} without end or an upload`, async () => {
        const el = await mount(agent());
        await type(el, 'typed');
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        mic(el).click();
        const r = FakeRecognition.last!;
        r.allow();
        if (reason === 'Stop') mic(el).click();
        if (reason === 'aborted') r.fail('aborted');
        clock.tick(reason === 'stall' ? 25_000 : 2050);
        clock.restore();
        r.say('late');
        await el.updateComplete;
        expect(byId(el, 'composer-voice-reason')).to.exist;
        expect(mic(el).getAttribute('aria-pressed')).to.equal('false');
        expect(message(el)).to.equal('typed');
        expect(recorder.requests()).to.equal(0);
        expect(uploads().length).to.equal(0);
        expect(controlCalls(fetchStub).length).to.equal(0);
      });
    }

    it('never starts recognition when the browser ignores the on-device setting', async () => {
      class NonLocal extends FakeRecognition {
        get processLocally(): boolean {
          return false;
        }
        set processLocally(_value: boolean) {}
      }
      (window as unknown as Record<string, unknown>).SpeechRecognition =
        NonLocal;
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      expect(FakeRecognition.last!.started).to.equal(0);
      expect(byId(el, 'composer-voice-reason')).to.exist;
      expect(recorder.requests()).to.equal(0);
    });

    it('drops the server offer when the session changes', async () => {
      const el = await mount(agent());
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      el.sessionId = 'new';
      await el.updateComplete;
      expect(Boolean(byId(el, 'composer-voice-server'))).to.be.false;
      expect(recorder.requests()).to.equal(0);
    });

    it('discards audio when the session changes while Stop is pending', async () => {
      const el = await mount(agent());
      mic(el).click();
      FakeRecognition.last!.fail('network');
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => shown(el).includes('Recording.'));
      const r = FakeMediaRecorder.last!;
      r.stop = () => {
        r.state = 'inactive';
      };
      mic(el).click();
      el.sessionId = 'new';
      await el.updateComplete;
      r.ondataavailable?.({ data: new Blob(['late'], { type: 'audio/webm' }) });
      r.onstop?.(new Event('stop'));
      await el.updateComplete;
      expect(uploads().length).to.equal(0);
      expect(recorder.tracks[0].stops).to.equal(1);
    });

    it('without on-device recognition it asks before recording', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      expect(recorder.requests()).to.equal(0);
      expect(shown(el)).to.contain('if this account has a speech model');
      // Audio goes to the account's speech model: no retention promise.
      expect(shown(el)).not.to.match(/keeps no audio/i);
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      await el.updateComplete;
      expect(shown(el)).to.contain('Recording');
      expect(uploads()).to.have.length(0);
    });

    it('Stop sends the chosen recording once and adds the words', async () => {
      FakeMediaRecorder.supported = ['audio/ogg;codecs=opus'];
      restoreRecognition();
      restoreRecognition = removeRecognition();
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      await el.updateComplete;
      mic(el).click();
      await waitUntil(() => message(el) === 'typed from the server');
      expect(uploads()).to.have.length(1);
      const file = (uploads()[0].args[1].body as FormData).get('audio') as File;
      expect(file.name).to.equal('agent-talk.ogg');
      expect(file.type).to.equal('audio/ogg;codecs=opus');
      expect(recorder.tracks[0]!.stopped).to.be.true;
      expect(controlCalls(fetchStub)).to.have.length(0);
    });

    it('a failed transcription makes no retention promise', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      fetchStub.callsFake(
        async () =>
          new Response(JSON.stringify({ detail: 'No speech model' }), {
            status: 404,
            headers: { 'Content-Type': 'application/json' },
          })
      );
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      await el.updateComplete;
      mic(el).click();
      await waitUntil(() => shown(el).includes('no speech model'));
      expect(shown(el)).not.to.match(/nothing was kept/i);
    });

    it('another session aborts dictation and ignores late words', async () => {
      const el = await mount(agent());
      await type(el, 'typed');
      mic(el).click();
      const r = FakeRecognition.last!;
      r.allow();
      r.say('meant for the old one', false);
      el.sessionId = 'sess-2';
      await el.updateComplete;
      expect(r.aborted).to.equal(1);
      expect(message(el)).to.equal('typed');
      r.say('late');
      expect(message(el)).to.equal('typed');
    });

    it('leaving while recording releases the microphone and sends nothing', async () => {
      restoreRecognition();
      restoreRecognition = removeRecognition();
      const el = await mount(agent());
      mic(el).click();
      await el.updateComplete;
      byId(el, 'composer-voice-server')!.click();
      await waitUntil(() => recorder.requests() === 1);
      el.remove();
      await new Promise((r) => setTimeout(r, 10));
      expect(recorder.tracks[0]!.stopped).to.be.true;
      expect(uploads()).to.have.length(0);
    });
  });
});
