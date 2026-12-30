import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { consoleRouteLoadingRenderer } from '../../console-loading';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { Router, router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type { SessionRow } from '../../session-reader-api';
import { resetSessionWindowsForTests } from '../../utils/session-window';
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import {
  caseDuration,
  controllerLabel,
  hostedReadOnlyReason,
  hostedTalkPath,
  isHostedThread,
  NO_ACCESS,
  NO_ACCESS_HELP,
  readOnlyReason,
  sessionFacts,
  sessionTabs,
  TAKEOVER_NOTICE,
  type SessionCaseView,
} from './session-case-view';
import './session-case-view';
import { formatEstimate, retentionText } from '../../work-case-api';
import { NEW_SESSION_WAITING } from '../../components/session-new-dialog';
import { costText } from '../../components/session-case-blocks';
import { sessionPrice } from '../../components/session-table';

const ID = '10420000-0000-4000-8000-000000000001';
const AGENT = 'a0000000-0000-4000-8000-00000000000a';

function row(overrides: Partial<SessionRow> = {}): SessionRow {
  return {
    id: ID,
    runtime_session_id: ID,
    conversation_id: null,
    execution_id: null,
    flow_id: null,
    title: 'Check refund retries',
    display_title: 'Check refund retries',
    terminal_location: { multiplexer: 'herdr', tab_label: 'api-fixes' },
    source: 'claude_code',
    state: 'live',
    agent_id: AGENT,
    agent_kind: 'claude_code',
    agent_name: 'Claude Code',
    model: 'example-model',
    started_at: new Date(Date.now() - 600_000).toISOString(),
    last_activity_at: new Date().toISOString(),
    last_exchange_at: null,
    duration_seconds: 600,
    turn_count: 4,
    request_count: 9,
    estimated_cost: 0.0123,
    cost_withheld: false,
    can_continue: true,
    control: {
      version: 'v1',
      delivery: 'send',
      mode: 'local',
      turn_state: 'idle',
      controller: 'local',
      can_release: false,
      queued_prompts: 0,
      owner: true,
      offline_reason: null,
      remaining_turns: null,
      idle_deadline: null,
    },
    match_id: null,
    excerpt: null,
    ...overrides,
  };
}

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

const agent = {
  id: AGENT,
  display_name: 'Claude Code',
  agent_kind: 'claude_code',
  control_enabled: true,
  control_online: true,
  control_capabilities: ['release', 'interrupt', 'send_text_prompt'],
  supports_interrupt: true,
};

describe('session-case-view', () => {
  let cache: ConsoleReadCache;
  let summary: () => Response;
  let resolves: number;
  let released: number;
  let releaseStatus: number;
  let receiptAction: 'send_message' | 'release';
  let extra: (url: URL, init?: RequestInit) => Response | null;

  const mount = async (
    search = '?mode=live',
    permissions: string[] | null = null,
    optimize = false
  ): Promise<SessionCaseView> => {
    features = optimize;
    history.replaceState(null, '', `/console/sessions/${ID}${search}`);
    setConsoleSession({ enabled: true, permissions, cache });
    const el = await fixture<SessionCaseView>(
      html`<session-case-view></session-case-view>`
    );
    await waitUntil(() => resolves > 0 || !!shadow(el, 'work-case'));
    await waitUntil(
      () => (frame(el)?.heading ?? '') !== '' || !!frame(el)?.noAccess,
      'case did not load'
    );
    return el;
  };
  let features = false;
  let scopeBodies: unknown[] = [];
  let optimizeRequest: ((path: string) => Response) | undefined;
  const shadow = (el: Element, selector: string): HTMLElement | null =>
    el.shadowRoot!.querySelector(selector);
  const frame = (el: Element) =>
    shadow(el, 'work-case') as
      | (HTMLElement & {
          heading: string;
          noAccess: string;
          tabs: { id: string; label: string }[];
          tab: string;
          compact: boolean;
          empty: string;
          facts: string[];
        })
      | null;

  beforeEach(async () => {
    await loadShoelaceTokens();
    await setViewport({ width: 1280, height: 900 });
    resetSessionWindowsForTests();
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      scope: 'own',
      account: 'acct',
      accessRevision: 'one',
    });
    localStorage.setItem('accessToken', 'test-only');
    resolves = 0;
    released = 0;
    receiptAction = 'send_message';
    releaseStatus = 200;
    summary = () => json(row());
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    extra = () => null;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (optimizeRequest && url.pathname.includes('/optimizations/')) {
        if (url.pathname.endsWith('/scope'))
          scopeBodies.push(JSON.parse(String(init?.body)));
        return optimizeRequest(url.pathname);
      }
      if (optimizeRequest && url.pathname.endsWith('/turns'))
        return json({
          items: [
            {
              id: url.searchParams.get('around') ?? 'latest',
              prompt: 'Check inventory',
              answer: 'Reviewed',
              estimated_cost: null,
              total_tokens: 120,
              tools: [],
              tool_count: 0,
              timestamp: new Date().toISOString(),
              facts: [],
            },
          ],
          total: 155,
          watermark: 201,
        });
      if (optimizeRequest && url.pathname.includes('/cases/session/'))
        return json(evidence());
      const special = extra(url, init);
      if (special) return special;
      if (url.pathname === '/api/v1/sessions/resolve') {
        resolves++;
        return summary();
      }
      if (url.pathname === '/api/v1/features')
        return json({ features: { session_optimization: features } });
      if (url.pathname === `/api/v1/agents/${AGENT}`)
        return json({ agent, sessions: [] });
      if (url.pathname.endsWith('/control/prompts'))
        throw new TypeError('Synthetic disconnect');
      if (url.pathname.includes('/control/receipts/'))
        return json({
          command_id: 'sample',
          target_session_id: ID,
          state: 'confirmed',
          action: receiptAction,
        });
      if (url.pathname.endsWith('/control/release')) {
        released++;
        return json(
          {
            command_id: 'release',
            receipt: {
              command_id: 'release',
              target_session_id: ID,
              action: 'release',
              state: 'confirmed',
            },
          },
          releaseStatus
        );
      }
      if (url.pathname.endsWith('/control'))
        return json({
          mode: 'command',
          delivery: 'turn',
          runtime_session_id: ID,
          managed_agent_id: AGENT,
        });
      // Reader internals (turns, events) are covered by their own suites.
      return json({ items: [], total: 0 }, 404);
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    cache.dispose();
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState(null, '', '/');
  });

  it('orders Live, Replay, Optimize and draws no chain around the transcript', async () => {
    const current = evidence();
    current.cost.estimated_cost = 0.0123;
    current.cost.unpriced_requests = 0;
    extra = (url) =>
      url.pathname.includes('/cases/session/') ? json(current) : null;
    expect(sessionTabs(true).map((tab) => tab.label)).to.deep.equal([
      'Live',
      'Replay',
      'Optimize',
    ]);
    expect(sessionTabs(false).map((tab) => tab.id)).to.deep.equal([
      'live',
      'replay',
    ]);
    const el = await mount('?mode=live', null, true);
    await waitUntil(() => frame(el)!.tabs.length === 3);
    expect(frame(el)!.getAttribute('kind')).to.equal('session');
    expect(frame(el)!.shadowRoot!.querySelector('ol.chain')).to.equal(null);
    expect(frame(el)!.heading).to.equal('api-fixes · Check refund retries');
    expect(document.title).to.contain(
      'api-fixes · Check refund retries · Claude Code · S-1042'
    );
    expect(frame(el)!.facts).to.include('example-model');
    expect(frame(el)!.facts).to.include('$0.0123 est.');
  });

  it('shows the result of the worker an alert points at', async () => {
    extra = (url) =>
      url.pathname.endsWith('/runtime-sessions/workers/spawns/spawn-1')
        ? json({
            id: ID,
            spawn_id: 'spawn-1',
            parent_session_id: 'parent',
            task: 'Refresh docs',
            exited: true,
            supervision_state: 'failed',
            inbox_item_id: 'worker:spawn-1',
            outcome: {
              state: 'failed',
              summary: 'The build could not finish.',
              pull_requests: [],
            },
          })
        : null;
    const el = await mount('?spawn_id=spawn-1');
    await waitUntil(() =>
      shadow(el, 'worker-results-view')?.shadowRoot?.querySelector('article')
    );
    const card = shadow(el, 'worker-results-view')!.shadowRoot!;
    expect(card.textContent).to.contain('Refresh docs');
    expect(card.querySelector('a[data-inbox]')!.textContent).to.equal(
      'Open in Inbox'
    );
    const plain = await mount('?mode=live');
    expect(shadow(plain, 'worker-results-view')).to.equal(null);
  });

  it('shows a session skeleton while the case module loads without a session read', async () => {
    setConsoleSession({ enabled: true, permissions: null, cache });
    const parent = await fixture<HTMLElement>(html`<div></div>`);
    const cancel = consoleRouteLoadingRenderer.pending({
      parent,
      pathname: '/console/sessions/' + ID,
      atOutlet: false,
    });
    await waitUntil(() =>
      parent
        .querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector('[data-skeleton-row]')
    );
    const root = parent.querySelector('console-route-skeleton')!.shadowRoot!;
    expect(root.querySelector('h1')!.textContent).to.equal('Session');
    expect(root.querySelector('.case-chain')).to.equal(null);
    expect(resolves).to.equal(0);
    cancel();
  });

  /** Requests the page sent to end or stop, as "METHOD path body". */
  function recordEndings(): string[] {
    const sent: string[] = [];
    extra = (url, init) => {
      const ends =
        init?.method === 'PATCH' &&
        url.pathname.endsWith('/runtime-sessions/' + ID);
      const stops = url.pathname.endsWith(`/runner-sessions/${ID}/stop`);
      if (!ends && !stops) return null;
      const body = JSON.parse(String(init?.body));
      sent.push(ends ? body.action : body.mode);
      if (ends) summary = () => json(row({ state: 'ended' }));
      return json({ session_id: ID, state: 'stopping' });
    };
    return sent;
  }

  async function answer(
    title: string,
    press: 'confirm' | 'cancel'
  ): Promise<void> {
    const root = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(
      () =>
        root()?.querySelector('sl-dialog[open]') &&
        root()!.textContent!.includes(title),
      'no confirmation: ' + title
    );
    root()!
      .querySelector<HTMLElement>(
        press === 'confirm'
          ? '[data-testid=confirm-dialog-confirm]'
          : '.cancel, sl-button[slot=footer]'
      )!
      .click();
    await waitUntil(() => !root()?.querySelector('sl-dialog[open]'));
    // The next question must not meet this one's closing animation.
    resetConfirmDialogForTests();
  }

  it('ends a live session from Live, after asking', async () => {
    const sent = recordEndings();
    const el = await mount('?mode=live', ['manage_runtime_sessions']);
    const end = () => shadow(el, '[data-testid="case-end-session"]');
    await waitUntil(() => Boolean(end()));
    expect(Boolean(shadow(el, '[data-testid="case-stop-runner"]'))).to.equal(
      false
    );
    end()!.click();
    await answer('End session', 'cancel');
    expect(sent).to.deep.equal([]);
    await el.updateComplete;
    end()!.click();
    await answer('End session', 'confirm');
    await waitUntil(() => sent.length === 1);
    expect(sent).to.deep.equal(['end']);
    // Nothing left to end once the server says so.
    await waitUntil(() => !end());
  });

  describe('when the agent has a key of its own', () => {
    let sent: string[];
    const outlives = (can_pause: boolean) => {
      sent = recordEndings();
      const endings = extra;
      extra = (url, init) => {
        if (url.pathname.endsWith('/end-effect'))
          return json({
            key_keeps_working: true,
            agent: { id: AGENT, name: 'Example agent', can_pause },
          });
        if (init?.method === 'PATCH' && url.pathname.endsWith('/' + AGENT)) {
          sent.push(JSON.parse(String(init.body)).lifecycle_action);
          return json(agent);
        }
        return endings(url, init);
      };
    };
    const question = () => document.querySelector('confirm-dialog')?.shadowRoot;
    const ask = async () => {
      const el = await mount('?mode=live', ['manage_runtime_sessions']);
      await waitUntil(() => shadow(el, '[data-testid="case-end-session"]'));
      shadow(el, '[data-testid="case-end-session"]')!.click();
      await waitUntil(() => question()?.querySelector('sl-dialog[open]'));
      return el;
    };

    it('says ending stops nothing, and pauses the agent instead', async () => {
      outlives(true);
      const el = await ask();
      const words = question()!.textContent!;
      expect(words).to.contain('This does not stop Example agent.');
      expect(words).to.contain('Its own key keeps working');
      expect(words).not.to.contain('nothing more is recorded');
      question()!
        .querySelector<HTMLElement>(
          '[data-testid="confirm-dialog-alternative"]'
        )!
        .click();
      await waitUntil(() => sent.length === 1);
      expect(sent).to.deep.equal(['suspend']);
      expect(shadow(el, '[data-testid="session-ended-note"]')).to.equal(null);
    });

    it('offers no pause to somebody who may not', async () => {
      outlives(false);
      await ask();
      expect(
        question()!.querySelector('[data-testid="confirm-dialog-alternative"]')
      ).to.equal(null);
      expect(question()!.textContent).to.contain('ask someone who manages');
      await answer('End session', 'cancel');
      expect(sent).to.deep.equal([]);
    });

    it('keeps looking after the end, and says when calls came back', async () => {
      outlives(true);
      const el = await ask();
      await answer('End session', 'confirm');
      const note = () => shadow(el, '[data-testid="session-ended-note"]');
      await waitUntil(() => note()?.textContent?.includes('can still call'));
      await waitUntil(
        () => (el as unknown as { row: SessionRow }).row.state === 'ended'
      );
      // The agent's next call opened the session again.
      summary = () => json(row({ state: 'live' }));
      const page = el as unknown as {
        factsTimer: number | null;
        rereadFacts(): Promise<void>;
      };
      expect(page.factsTimer, 'keeps reading by itself').not.to.equal(null);
      window.clearTimeout(page.factsTimer!);
      await page.rereadFacts();
      await waitUntil(() => note()?.textContent?.includes('called again'));
      shadow(el, '[data-testid="session-pause-agent"]')!.click();
      await waitUntil(() => sent.length === 2);
      expect(sent).to.deep.equal(['end', 'suspend']);
      await waitUntil(() => !note());
    });
  });

  it('stops the runner from Live and then offers to kill it', async () => {
    summary = () => json(row({ source: 'runner_session' }));
    const sent = recordEndings();
    const el = await mount('?mode=live', ['execute_flows']);
    const stop = () => shadow(el, '[data-testid="case-stop-runner"]')!;
    await waitUntil(() => Boolean(stop()));
    expect(Boolean(shadow(el, '[data-testid="case-end-session"]'))).to.equal(
      false
    );
    stop().click();
    await answer('Stop session', 'confirm');
    await waitUntil(() => stop().textContent!.includes('Kill'));
    stop().click();
    await answer('Kill session', 'confirm');
    await waitUntil(() => sent.length === 2);
    expect(sent).to.deep.equal(['graceful', 'kill']);
  });

  for (const [why, search, permissions, overrides] of [
    [
      'without the permission to end sessions',
      '?mode=live',
      ['view_runtime_sessions'],
      { source: 'runner_session' },
    ],
    ['once it ended', '?mode=live', null, { state: 'ended' }],
  ] as [string, string, string[] | null, Partial<SessionRow>][]) {
    it(`offers no second way to end a session ${why}`, async () => {
      summary = () => json(row(overrides));
      const el = await mount(search, permissions);
      await el.updateComplete;
      for (const id of ['case-end-session', 'case-stop-runner'])
        expect(Boolean(shadow(el, `[data-testid="${id}"]`))).to.equal(false);
    });
  }

  for (const search of ['?mode=replay', '?mode=live&replay=timeline'])
    it(`keeps ending a session in More, not beside the timeline, at ${search}`, async () => {
      const el = await mount(search, null);
      await waitUntil(() =>
        Boolean(shadow(el, '[data-testid="case-end-session"]'))
      );
      const reader = () =>
        el.shadowRoot!.querySelector('preloop-session-observer')!;
      await waitUntil(() => reader());
      expect(reader().features?.endSession).to.equal(false);
    });

  it('says why a session could not be ended', async () => {
    extra = (url, init) =>
      init?.method === 'PATCH' && url.pathname.includes('/runtime-sessions/')
        ? json({ detail: 'Not allowed here' }, 403)
        : null;
    const el = await mount('?mode=live', null);
    await waitUntil(() =>
      Boolean(shadow(el, '[data-testid="case-end-session"]'))
    );
    shadow(el, '[data-testid="case-end-session"]')!.click();
    await answer('End session', 'confirm');
    await waitUntil(() => Boolean(shadow(el, '.control-error')));
  });

  it('leads from a subagent to its parent and lists its own subagents', async () => {
    summary = () =>
      json(
        row({
          is_subagent: true,
          parent: { id: 'parent-id', title: 'Plan the release' },
          subagents: { total: 2, running: 1, finished: 1 },
        })
      );
    const el = await mount();
    const links = (
      frame(el) as unknown as { links: { label: string; href: string }[] }
    ).links;
    expect(links[0]!.label).to.equal('Subagent of Plan the release');
    expect(links[0]!.href).to.contain('/console/sessions/parent-id');
    const fold = shadow(el, '[data-testid="case-subagents"]')!;
    expect(fold.shadowRoot!.textContent).to.contain('2 subagents');
  });

  describe('while turns arrive', () => {
    let current: ReturnType<typeof evidence>;
    const live = (el: Element) => shadow(el, 'session-live-transcript')!;
    const changed = (el: Element) =>
      live(el).dispatchEvent(new CustomEvent('session-turns-changed'));
    const open = async () => {
      current = evidence();
      current.cost.estimated_cost = 0.01;
      current.cost.unpriced_requests = 0;
      summary = () => json(row({ turn_count: 3 }));
      extra = (url) =>
        url.pathname.includes('/cases/session/') ? json(current) : null;
      const el = await mount();
      await waitUntil(() => frame(el)!.facts.includes('$0.0100 est.'));
      expect(frame(el)!.facts).to.include('3 turns');
      return el;
    };

    it('keeps the header and the case box in step', async () => {
      const el = await open();
      const before = resolves;
      summary = () => json(row({ turn_count: 5, duration_seconds: 7_200 }));
      current.cost.estimated_cost = 0.25;
      for (let index = 0; index < 5; index++) changed(el);
      const costs: boolean[] = [];
      await waitUntil(
        () => {
          costs.push(frame(el)!.facts.some((fact) => fact.endsWith(' est.')));
          return frame(el)!.facts.includes('5 turns');
        },
        'the header kept its first values',
        { timeout: 3_000 }
      );
      expect(frame(el)!.facts).to.include('$0.2500 est.');
      expect(frame(el)!.facts).to.include('2h 0m');
      // One read for five changes, and no value went away meanwhile.
      expect(resolves).to.equal(before + 1);
      expect(costs).not.to.include(false);
      // The next change waits its turn.
      changed(el);
      await new Promise((resolve) => setTimeout(resolve, 900));
      expect(resolves).to.equal(before + 1);
    });

    it('reads them again after the live connection came back', async () => {
      startLive();
      try {
        const el = await open();
        const before = resolves;
        summary = () => json(row({ turn_count: 6 }));
        dropLive();
        returnLive();
        await waitUntil(
          () => frame(el)!.facts.includes('6 turns'),
          'the header kept its first values',
          { timeout: 3_000 }
        );
        expect(resolves).to.equal(before + 1);
      } finally {
        endLive();
      }
    });

    it('keeps the last values when a read fails', async () => {
      const el = await open();
      const before = resolves;
      summary = () => json({}, 500);
      changed(el);
      await waitUntil(() => resolves > before, '', { timeout: 3_000 });
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(frame(el)!.facts).to.include('3 turns');
      expect(frame(el)!.facts).to.include('$0.0100 est.');
    });

    it('hides the cost once the reader may not see it', async () => {
      const el = await open();
      summary = () => json(row({ turn_count: 5, cost_withheld: true }));
      changed(el);
      await waitUntil(() => frame(el)!.facts.includes('5 turns'), '', {
        timeout: 3_000,
      });
      await el.updateComplete;
      expect(frame(el)!.facts.join()).not.to.contain('est.');
    });

    it('closes the page once access is gone', async () => {
      const el = await open();
      summary = () => json({ detail: 'Not found' }, 404);
      changed(el);
      await waitUntil(() => !!frame(el)!.noAccess, '', { timeout: 3_000 });
    });
  });

  it('reads one authorized summary and never the session list', async () => {
    await mount();
    const calls = (window.fetch as sinon.SinonStub).getCalls();
    const paths = calls.map(
      (call) => new URL(String(call.args[0]), location.origin).pathname
    );
    expect(paths).to.include('/api/v1/sessions/resolve');
    expect(paths).not.to.include('/api/v1/sessions/query');
    expect(paths).not.to.include('/api/v1/runtime-sessions');
  });

  for (const queued of [true, false]) {
    it(
      queued
        ? 'offers a queued terminal prompt without takeover'
        : 'shows the resumable preview before sending',
      async () => {
        summary = () =>
          json(
            row({
              control: {
                ...row().control,
                delivery: queued ? 'queue' : 'send',
              },
            })
          );
        extra = (url) =>
          url.pathname.endsWith('/control')
            ? json({
                runtime_session_id: ID,
                managed_agent_id: AGENT,
                mode: queued ? 'note' : 'command',
                reason_code: queued ? 'terminal_session' : null,
                delivery_preview: {
                  state: queued ? 'next_step' : 'resumes_session',
                  description: queued
                    ? 'Delivered at the next step'
                    : 'Resumes this session',
                },
              })
            : null;
        const el = await mount();
        await waitUntil(() =>
          shadow(el, 'talk-composer')?.shadowRoot?.textContent?.includes(
            queued ? 'queued as the next prompt' : 'Resumes this session'
          )
        );
        if (queued)
          expect(shadow(el, '[data-testid=takeover-notice]')).to.equal(null);
      }
    );
  }

  it('docks one Send in writable Live with the takeover notice below', async () => {
    const el = await mount();
    await waitUntil(() => shadow(el, 'talk-composer'), 'no composer');
    const composer = shadow(el, 'talk-composer')!;
    expect(composer.hasAttribute('docked')).to.equal(true);
    expect(
      shadow(el, '[data-testid="takeover-notice"]')!.textContent
    ).to.contain(TAKEOVER_NOTICE);
    // Not the holder yet: no Release anywhere.
    expect(shadow(el, '[data-testid="case-release"]')).to.equal(null);
    expect(
      composer.shadowRoot?.querySelector('[data-testid="composer-stop"]')
    ).to.equal(null);
  });

  it('focuses the admitted Live composer from a compose handoff without sending', async () => {
    const el = await mount('?mode=live&compose=1');
    await waitUntil(() => shadow(el, 'talk-composer'), 'no composer');
    const composer = shadow(el, 'talk-composer')!;
    await waitUntil(
      () => !!composer.shadowRoot?.querySelector('sl-textarea'),
      'no input'
    );
    const input = composer.shadowRoot!.querySelector('sl-textarea')!;
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement === composer &&
        composer.shadowRoot!.activeElement === input,
      'composer not focused'
    );
    expect(new URL(location.href).searchParams.has('compose')).to.equal(false);
    expect(new URL(location.href).searchParams.get('mode')).to.equal('live');
    const sends = (window.fetch as sinon.SinonStub)
      .getCalls()
      .filter(
        (call) => (call.args[1] as RequestInit | undefined)?.method === 'POST'
      )
      .map((call) => new URL(String(call.args[0]), location.origin).pathname)
      .filter((path) => /messages|send|prompt|claim/.test(path));
    expect(sends).to.eql([]);
  });

  it('shows header-only Release to the holder in every mode', async () => {
    summary = () =>
      json(
        row({
          control: { ...row().control, controller: 'you', can_release: true },
        })
      );
    const el = await mount();
    await waitUntil(() => shadow(el, '[data-testid="case-release"]'));
    expect(shadow(el, '[data-testid="takeover-notice"]')).to.equal(null);
    for (const mode of ['replay', 'optimize', 'live']) {
      frame(el)!.dispatchEvent(
        new CustomEvent('case-tab', { detail: { tab: mode }, bubbles: true })
      );
      await el.updateComplete;
      expect(shadow(el, '[data-testid="case-release"]'), mode).not.to.equal(
        null
      );
      expect(new URL(location.href).searchParams.get('mode')).to.equal(mode);
    }
  });

  it('rewraps a live draft across widths without losing control or resizing in a loop', async () => {
    summary = () =>
      json(
        row({
          control: { ...row().control, controller: 'you', can_release: true },
        })
      );
    const el = await mount();
    await waitUntil(() => shadow(el, 'talk-composer'));
    const dock = shadow(el, 'talk-composer')!;
    await waitUntil(() => shadow(dock, 'sl-textarea'));
    const draft = shadow(dock, 'sl-textarea')! as HTMLElement & {
      value: string;
    };
    const message = 'Confirm the next step. '.repeat(8);
    draft.value = message;
    draft.dispatchEvent(new CustomEvent('sl-input'));
    const field = shadow(draft, 'textarea')!;
    const paint = () =>
      new Promise<void>((done) => requestAnimationFrame(() => done()));
    await paint();
    await paint();
    const wide = field.clientHeight;
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: width === 390 ? 844 : 900 });
      await paint();
      await paint();
      expect(field.clientHeight).to.be.at.least(field.scrollHeight);
      if (width === 390) expect(field.clientHeight).to.be.greaterThan(wide);
      if (width === 1280) expect(field.clientHeight).to.equal(wide);
      expect(draft.value).to.equal(message);
      expect(shadow(el, '[data-testid="case-release"]')).to.exist;
    }
    expect(released).to.equal(0);
  });

  it('broadcasts an acknowledged release and keeps Release with Retry on failure', async () => {
    summary = () =>
      json(
        row({
          control: { ...row().control, controller: 'you', can_release: true },
        })
      );
    const el = await mount();
    await waitUntil(() => shadow(el, '[data-testid="case-release"]'));
    const channel = new BroadcastChannel('preloop-session-hints-acct');
    const hints: unknown[] = [];
    channel.onmessage = (event) => hints.push(event.data);
    shadow(el, '[data-testid="case-release"]')!.click();
    await waitUntil(() => hints.length === 1, 'no hint');
    expect(hints[0]).to.include({ id: ID, kind: 'release' });
    expect(released).to.equal(1);

    releaseStatus = 500;
    shadow(el, '[data-testid="case-release"]')!.click();
    await waitUntil(
      () =>
        shadow(el, '[data-testid="case-release"]')?.textContent?.includes(
          'Retry release'
        ),
      'no retry'
    );
    expect(shadow(el, '.control-error')).not.to.equal(null);
    channel.close();
  });

  it('reconciles on reconnect without posting twice or sharing the draft', async () => {
    summary = () =>
      json(
        row({
          control: {
            ...row().control,
            mode: 'remote',
            controller: 'you',
            can_release: true,
          },
        })
      );
    const el = await mount();
    const composer = () => shadow(el, 'talk-composer');
    const input = () => composer()?.shadowRoot!.querySelector('sl-textarea');
    await waitUntil(() => input() && !input()!.disabled);
    const post = sinon.spy(BroadcastChannel.prototype, 'postMessage');
    input()!.value = 'Synthetic input';
    input()!.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    input()!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    const label = () => shadow(composer()!, '.receipt')?.textContent;
    await waitUntil(() => label()?.includes('Check delivery'));
    window.dispatchEvent(new Event('online'));
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => label()?.includes('Delivery confirmed'));
    const calls = (window.fetch as sinon.SinonStub).getCalls();
    const prompts = calls.filter((c) => String(c.args[0]).endsWith('/prompts'));
    expect(prompts).to.have.length(1);
    const body = JSON.parse(prompts[0].args[1].body);
    const reads = calls.filter((c) => String(c.args[0]).includes('/receipts/'));
    expect(reads).to.have.length(1);
    expect(String(reads[0].args[0])).to.include(body.client_request_id);
    const hints = post
      .getCalls()
      .map((c) => c.args[0])
      .filter((h) => h.kind === 'send');
    expect(hints).to.have.length(1);
    expect(hints[0]).to.have.keys('id', 'revision', 'kind');
    expect(JSON.stringify(hints)).not.to.include('Synthetic');
    expect(JSON.stringify(hints)).not.to.include(body.client_request_id);
  });

  it('checks a lost release reply without authorizing another hand-back', async () => {
    summary = () =>
      json(
        row({
          control: {
            ...row().control,
            mode: 'remote',
            controller: 'you',
            can_release: true,
          },
        })
      );
    const el = await mount();
    const button = () => shadow(el, '[data-testid="case-release"]');
    await waitUntil(() => button());
    releaseStatus = 503;
    receiptAction = 'release';
    button()!.click();
    await waitUntil(() => button()?.textContent?.includes('Retry release'));
    button()!.click();
    await waitUntil(() =>
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((c) => String(c.args[0]).includes('/receipts/'))
    );
    await waitUntil(() => !shadow(el, '.control-error'));
    expect(released).to.equal(1);
  });

  it('rereads controller on a hint for this session only', async () => {
    const el = await mount();
    const before = resolves;
    const other = new BroadcastChannel('preloop-session-hints-acct');
    other.postMessage({ id: 'another', revision: 'x', kind: 'send' });
    other.postMessage({ id: ID, revision: 'v2', kind: 'release' });
    await waitUntil(() => resolves === before + 1, 'no reread');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(resolves).to.equal(before + 1);
    other.close();
    expect(el.isConnected).to.equal(true);
  });

  it('keeps Replay to one header primary, Play, and hides the composer', async () => {
    const el = await mount('?mode=replay');
    await waitUntil(() => shadow(el, '[data-testid="case-play"]'));
    expect(
      shadow(el, '[data-testid="case-play"]')!.getAttribute('variant')
    ).to.equal('primary');
    await waitUntil(() => shadow(el, '[data-testid="case-dock"]'));
    expect(
      shadow(el, '[data-testid="case-dock"]')!.hasAttribute('hidden')
    ).to.equal(true);
  });

  it('read-only Live has neither Send nor Release and focuses the reason from an old Talk link', async () => {
    expect(readOnlyReason(row(), ['view_runtime_sessions'], null)).to.contain(
      'Sending needs permission'
    );
    expect(
      readOnlyReason(row({ state: 'ended' }), null, agent as never)
    ).to.contain('ended');
    expect(
      readOnlyReason(
        row({ control: { ...row().control, delivery: 'blocked' } }),
        null,
        agent as never
      )
    ).to.contain('unavailable');
    const missing = readOnlyReason(
      row({
        control: {
          ...row().control,
          delivery: 'blocked',
          offline_reason: 'not_installed',
        },
      }),
      null,
      agent as never
    );
    expect(missing).to.contain('Install the plugin');
    expect(missing).not.to.contain('not_installed');
    const el = await mount('?mode=talk', ['view_runtime_sessions']);
    await waitUntil(() => shadow(el, '[data-testid="read-only-reason"]'));
    expect(shadow(el, 'talk-composer')).to.equal(null);
    expect(shadow(el, '[data-testid="case-release"]')).to.equal(null);
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement ===
        shadow(el, '[data-testid="read-only-reason"]'),
      'reason not focused'
    );
    expect(new URL(location.href).searchParams.has('compose')).to.equal(false);
  });

  it('restores window=1 as a compact case with a way back and no window launcher', async () => {
    const el = await mount('?window=1&mode=live');
    expect(frame(el)!.compact).to.equal(true);
    expect(shadow(el, '[data-testid="case-full-console"]')).not.to.equal(null);
    expect(shadow(el, '[data-testid="case-open-window"]')).to.equal(null);
  });

  it('offers Open in window on wide screens only', async () => {
    const open = sinon.stub(window, 'open').returns({
      focus: () => {},
      closed: false,
      location: { href: 'about:blank' },
    } as unknown as Window);
    const el = await mount();
    const link = shadow(el, '[data-testid="case-open-window"]')!;
    expect(link.getAttribute('aria-label')).to.contain('Check refund retries');
    link.click();
    expect(open.firstCall.args[1]).to.equal(`preloop-session-acct-${ID}`);
    await setViewport({ width: 390, height: 844 });
    await waitUntil(() => !shadow(el, '[data-testid="case-open-window"]'));
  });

  it('gives the conversation the room of the header on a phone, not beside it', async () => {
    const el = await mount();
    const frame = shadow(el, 'work-case') as HTMLElement & {
      condensed: boolean;
    };
    const wheel = () =>
      shadow(el, '.reader')!.dispatchEvent(new WheelEvent('wheel'));
    wheel();
    await el.updateComplete;
    expect(frame.condensed).to.equal(false);
    await setViewport({ width: 390, height: 844 });
    await waitUntil(() => !shadow(el, '[data-testid="case-open-window"]'));
    // The latest reply is on the first screen, before anybody scrolls.
    expect(frame.condensed).to.equal(true);
    frame.dispatchEvent(new CustomEvent('case-expand'));
    await el.updateComplete;
    expect(frame.condensed).to.equal(false);
    // A pressed button must not move before the click lands.
    shadow(el, '[data-testid="open-requests"]')!.focus();
    await el.updateComplete;
    expect(frame.condensed).to.equal(false);
    wheel();
    await el.updateComplete;
    expect(frame.condensed).to.equal(true);
    frame.dispatchEvent(new CustomEvent('case-expand'));
    await el.updateComplete;
    expect(frame.condensed).to.equal(false);
  });

  it('arrives on a phone with the task, the state and the way to the rest', async () => {
    summary = () => json(row({ machine: 'workstation' }));
    await setViewport({ width: 390, height: 844 });
    const el = await mount();
    const root = frame(el)!.shadowRoot!;
    await waitUntil(() => root.querySelector('.details-toggle'));
    const visible = (selector: string) =>
      root.querySelector(selector)?.checkVisibility() ?? false;
    expect(visible('h1')).to.equal(true);
    expect(visible('.facts sl-badge')).to.equal(true);
    expect(visible('.condensed-fact')).to.equal(true);
    expect(root.querySelector('.condensed-fact')!.textContent?.trim()).to.equal(
      'You · workstation'
    );
    expect(visible('.details-toggle')).to.equal(true);
    expect(visible('.page-tabs')).to.equal(true);
    expect(visible('.page-crumb')).to.equal(false);
    root.querySelector<HTMLElement>('.details-toggle')!.click();
    await waitUntil(() => visible('.page-crumb'));
  });

  it('folds the subagents away with the header on a phone', async () => {
    summary = () =>
      json(row({ subagents: { total: 2, running: 1, finished: 1 } }));
    const el = await mount();
    await setViewport({ width: 390, height: 844 });
    await waitUntil(() => !shadow(el, '[data-testid="case-open-window"]'));
    const list = shadow(el, '[data-testid="case-subagents"]')!;
    const move = (target: Element) =>
      target.dispatchEvent(
        new WheelEvent('wheel', { bubbles: true, composed: true })
      );
    shadow(el, 'work-case')!.dispatchEvent(new CustomEvent('case-expand'));
    await el.updateComplete;
    // Scrolling the list itself keeps it open.
    move(list);
    await el.updateComplete;
    expect(getComputedStyle(list).display).not.to.equal('none');
    move(shadow(el, 'session-live-transcript')!);
    await el.updateComplete;
    expect(getComputedStyle(list).display).to.equal('none');
    shadow(el, 'work-case')!.dispatchEvent(new CustomEvent('case-expand'));
    await el.updateComplete;
    expect(getComputedStyle(list).display).not.to.equal('none');
  });

  for (const mode of ['optimize', 'replay'] as const)
    it(`shows the whole header and the subagents in ${mode} after a folded Live`, async () => {
      summary = () =>
        json(row({ subagents: { total: 2, running: 1, finished: 1 } }));
      const el = await mount();
      await setViewport({ width: 390, height: 844 });
      await waitUntil(() => !shadow(el, '[data-testid="case-open-window"]'));
      const folded = () => ({
        header: (frame(el) as HTMLElement & { condensed: boolean }).condensed,
        subagents:
          getComputedStyle(shadow(el, '[data-testid="case-subagents"]')!)
            .display === 'none',
      });
      const show = async (next: string) => {
        frame(el)!.dispatchEvent(
          new CustomEvent('case-tab', { detail: { tab: next } })
        );
        await el.updateComplete;
      };
      shadow(el, 'session-live-transcript')!.dispatchEvent(
        new WheelEvent('wheel', { bubbles: true, composed: true })
      );
      await el.updateComplete;
      expect(folded()).to.deep.equal({ header: true, subagents: true });
      await show(mode);
      expect(el['query'].mode).to.equal(mode);
      expect(folded()).to.deep.equal({ header: false, subagents: false });
      // Back in Live, "Details" is there to open both again.
      await show('live');
      expect(folded()).to.deep.equal({ header: true, subagents: true });
    });

  it('follows Live with the turn window and mounts requests on intent', async () => {
    const el = await mount();
    await waitUntil(() => !!shadow(el, 'session-live-transcript'));
    expect(shadow(el, 'preloop-session-observer')).to.equal(null);
    shadow(el, '[data-testid="open-requests"]')!.click();
    await waitUntil(() => !!shadow(el, 'preloop-session-observer'));
    expect(shadow(el, 'session-live-transcript')).to.equal(null);
  });

  it('restores a request link and clears it when switching to another session of the same agent', async () => {
    const el = await mount('?mode=live&replay=timeline&turn=t1');
    await waitUntil(() => shadow(el, 'preloop-session-observer'));
    await waitUntil(() => shadow(el, 'talk-composer'));
    const link = shadow(el, '[data-testid="case-open-window"]')!;
    expect(link.getAttribute('href')).to.include('turn=t1');
    expect(link.getAttribute('href')).to.include('replay=timeline');
    shadow(el, 'preloop-session-observer')!.dispatchEvent(
      new CustomEvent('case-live')
    );
    await waitUntil(() => shadow(el, 'session-live-transcript'));
    expect(location.search).not.to.include('replay=');
    const next = ID.slice(0, -1) + '2';
    summary = () =>
      json(
        row({ id: next, runtime_session_id: next, title: 'Second session' })
      );
    el.onAfterEnter({ params: { sessionId: next }, search: '?mode=live' });
    await waitUntil(() => frame(el)?.heading.includes('Second session'));
    await waitUntil(() => shadow(el, 'talk-composer'));
    expect(shadow(el, 'preloop-session-observer')).to.equal(null);
  });

  it('ignores a summary resolved just before the shell disposes the identity', async () => {
    const el = await mount('?window=1&mode=live');
    const refresh = Promise.resolve(row());
    sinon.stub(cache, 'read').returns({ refresh });
    el['refresh']();
    setConsoleSession(null);
    document.title = 'Console · Preloop';
    await refresh;
    expect(document.title).to.equal('Console · Preloop');
  });

  it('says the session is unavailable and discards it on lost access', async () => {
    summary = () => json({ detail: 'Not found' }, 404);
    const el = await mount();
    expect(frame(el)!.noAccess).to.equal(NO_ACCESS);
    expect(shadow(el, 'preloop-session-observer')).to.equal(null);
    expect(document.title).to.contain(NO_ACCESS);
  });

  describe('no access', () => {
    const accessCalls = (): string[] =>
      (window.fetch as sinon.SinonStub).args
        .map(([input]) => new URL(String(input), location.origin).pathname)
        .filter((path) => /access-request|effective-access/.test(path));
    const visibleText = (el: Element): string =>
      frame(el)!.shadowRoot!.textContent ?? '';

    for (const status of [403, 404]) {
      it(`gives the same generic guidance and no request action on ${status}`, async () => {
        summary = () => json({ detail: 'Not found' }, status);
        const el = await mount();
        await frame(el)!.updateComplete;
        const root = frame(el)!.shadowRoot!;
        expect(root.querySelector('h1')!.textContent!.trim()).to.equal(
          NO_ACCESS
        );
        expect(
          root
            .querySelector('[data-testid="no-access-help"]')!
            .textContent!.trim()
        ).to.equal(NO_ACCESS_HELP);
        const link = root.querySelector<HTMLAnchorElement>(
          '[data-testid="no-access-link"]'
        )!;
        expect(link.getAttribute('href')).to.equal('/console/sessions');
        expect(link.textContent!.trim()).to.equal('Go to Sessions');
        expect(root.querySelector('button,sl-button')).to.equal(null);
        expect(el.shadowRoot!.querySelector('access-request-dialog')).to.equal(
          null
        );
        expect(visibleText(el)).not.to.contain(ID);
        expect(visibleText(el)).not.to.contain('Check refund retries');
        expect(accessCalls()).to.deep.equal([]);
      });
    }

    it('keeps a way out of a session window that is unavailable', async () => {
      summary = () => json({ detail: 'Not found' }, 404);
      const el = await mount('?window=1&mode=live');
      await frame(el)!.updateComplete;
      await setViewport({ width: 390, height: 844 });
      expect(frame(el)!.compact).to.equal(true);
      const root = frame(el)!.shadowRoot!;
      expect(root.querySelector('.crumb')).to.equal(null);
      expect(
        root
          .querySelector('[data-testid="no-access-link"]')!
          .getAttribute('href')
      ).to.equal('/console/sessions');
      const target = root
        .querySelector('[data-testid="no-access-link"]')!
        .getBoundingClientRect();
      expect(target.height).to.be.at.least(44);
    });

    it('focuses the heading, then the link is next by keyboard', async () => {
      summary = () => json({ detail: 'Not found' }, 404);
      const el = await mount();
      await frame(el)!.updateComplete;
      const root = frame(el)!.shadowRoot!;
      await waitUntil(() => root.activeElement?.tagName === 'H1');
      await sendKeys({ press: 'Tab' });
      expect(root.activeElement?.getAttribute('data-testid')).to.equal(
        'no-access-link'
      );
    });

    it('clears a loaded session on scope loss and stops reading', async () => {
      const el = await mount();
      expect(frame(el)!.heading).to.contain('Check refund retries');
      expect(shadow(el, '[data-testid="no-access-link"]')).to.equal(null);
      summary = () => json({}, 403);
      el['refresh']();
      await waitUntil(() => !!frame(el)?.noAccess);
      await frame(el)!.updateComplete;
      expect(frame(el)!.heading).to.equal('');
      expect(visibleText(el)).not.to.contain('Check refund retries');
      const reads = resolves;
      el['refresh']();
      await new Promise((r) => setTimeout(r, 30));
      expect(resolves).to.equal(reads);
      expect(accessCalls()).to.deep.equal([]);
    });

    it('shows no guidance while a delayed read is pending or once authorized', async () => {
      let release!: () => void;
      const gate = new Promise<void>((r) => (release = r));
      const original = summary;
      summary = () => original();
      (window.fetch as sinon.SinonStub).callsFake(async (input) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname === '/api/v1/sessions/resolve') {
          resolves++;
          await gate;
          return summary();
        }
        return json({ items: [], total: 0 }, 404);
      });
      history.replaceState(null, '', `/console/sessions/${ID}?mode=live`);
      setConsoleSession({ enabled: true, permissions: null, cache });
      const el = await fixture<SessionCaseView>(
        html`<session-case-view></session-case-view>`
      );
      await waitUntil(() => !!frame(el));
      expect(frame(el)!.noAccess).to.equal('');
      expect(
        frame(el)!.shadowRoot!.querySelector('[data-testid="no-access-help"]')
      ).to.equal(null);
      release();
      await waitUntil(() => frame(el)!.heading !== '');
      expect(
        frame(el)!.shadowRoot!.querySelector('[data-testid="no-access-help"]')
      ).to.equal(null);
    });
  });

  it('defaults ended sessions to Replay with days and known control facts only', async () => {
    summary = () =>
      json(
        row({
          state: 'ended',
          duration_seconds: 5111760,
          control: { ...row().control, controller: 'unknown' },
        })
      );
    const el = await mount('?window=1');
    expect(frame(el)!.tab).to.equal('replay');
    expect(frame(el)!.facts).to.include('59 days');
    expect(sessionFacts(row({ duration_seconds: 26 * 3600 }))).to.include(
      '1d 2h'
    );
    expect(sessionFacts(row({ duration_seconds: 7 * 86400 }))).to.include(
      '7 days'
    );
    expect(frame(el)!.facts).not.to.include('Control unknown');
    expect(location.search).to.equal('?window=1&mode=replay');
    expect(document.title).to.contain('api-fixes · Check refund retries');
    expect(shadow(el, 'session-live-transcript')).to.equal(null);
    el.onAfterEnter({ params: { sessionId: ID }, search: '?mode=watch' });
    await el.updateComplete;
    expect(frame(el)!.tab).to.equal('live');
    el.onAfterEnter({ params: { sessionId: ID }, search: '' });
    await el.updateComplete;
    expect(frame(el)!.tab).to.equal('replay');
  });

  it('respects explicit Live on an ended session without offering follow', async () => {
    summary = () => json(row({ state: 'ended' }));
    extra = (url) =>
      url.pathname.endsWith('/turns')
        ? json({ items: [], total: 0, watermark: 0 })
        : null;
    const el = await mount(
      '?mode=live&turn=example&q=words&searchRef=private#anchor'
    );
    expect(location.search + location.hash).to.equal(
      '?mode=live&turn=example#anchor'
    );
    expect(frame(el)!.tab).to.equal('live');
    const transcript = shadow(el, 'session-live-transcript')!;
    expect((transcript as HTMLElement & { turnId: string }).turnId).to.equal(
      'example'
    );
    expect(shadow(transcript, '[data-testid=follow-toggle]')).to.equal(null);
    expect(transcript.shadowRoot!.textContent).not.to.contain('Following live');
  });

  it('keeps a disconnected session in Live', async () => {
    summary = () =>
      json(
        row({
          state: 'idle',
          control: {
            ...row().control,
            delivery: 'blocked',
            offline_reason: 'disconnected',
          },
        })
      );
    const el = await mount('');
    expect(frame(el)!.tab).to.equal('live');
    expect(shadow(el, '#read-only-reason')!.textContent).to.include(
      'disconnected'
    );
  });

  it('marks an empty session and names missing facts', async () => {
    summary = () =>
      json(row({ turn_count: 0, model: null, estimated_cost: null }));
    const el = await mount('?mode=replay');
    // Each mode says it once, in its own content: control-only history with
    // no counted prompt is never contradicted by a case notice.
    expect(frame(el)!.empty).to.equal('');
    const replay = shadow(el, 'preloop-session-observer')!;
    await waitUntil(() => shadow(el, '[data-testid="case-play"]'));
    const available = (replayable: boolean): boolean =>
      replay.dispatchEvent(
        new CustomEvent('replay-available', { detail: { replayable } })
      );
    available(false);
    await (el as any).updateComplete;
    expect(shadow(el, '[data-testid="case-play"]')).to.equal(null);
    available(true);
    await (el as any).updateComplete;
    expect(shadow(el, '[data-testid="case-play"]')).to.exist;
    const live = await mount();
    expect(frame(live)!.empty).to.equal('');
    expect(
      sessionFacts(row({ model: null, estimated_cost: null, request_count: 0 }))
    ).to.include.members(['Model not reported', 'Cost not metered']);
    expect(controllerLabel(row())).to.equal('Local session');
  });

  it('drops a cached estimate when the case hides spend or has no price', () => {
    const cost = {
      visible: false,
      metered: true,
      estimated_cost: null,
      currency: 'USD',
      requests: 1,
      unpriced_requests: 1,
      spend_href: null,
    };
    const cached = row({ estimated_cost: 12.34 });
    const hidden = sessionFacts(cached, cost);
    expect(hidden).not.to.include('$12.34 est.');
    expect(hidden).not.to.include('Cost not metered');
    const unpriced = sessionFacts(cached, { ...cost, visible: true });
    expect(unpriced).not.to.include('$12.34 est.');
    expect(unpriced).to.include('Price unknown');
    // A refused request used no tokens, so no price is missing.
    const refused = {
      ...cost,
      visible: true,
      requests: 3,
      unpriced_requests: 0,
      failed_requests: 3,
    };
    expect(sessionFacts(cached, refused)).to.include(
      'No cost, every request failed'
    );
    expect(costText(refused)).to.equal(
      'No cost, every request failed · 3 model requests'
    );
  });

  it('names covered use that has no cost of its own', () => {
    const covered = {
      estimated_cost: null,
      currency: null,
      unpriced_requests: 0,
      subscription: {
        request_count: 3,
        covered_requests: 3,
        api_equivalent_cost: 1.5,
      },
    };
    const cost = {
      visible: true,
      metered: true,
      requests: 3,
      spend_href: null,
      ...covered,
    };
    const label = 'Covered by subscription, about $1.50 at list price';
    const facts = sessionFacts(row(), cost);
    expect(facts).to.include(label);
    expect(facts).not.to.include('Price unknown');
    expect(costText(cost)).to.equal(label + ' · 3 model requests');
    expect(sessionPrice(row({ request_count: 3, ...covered }))).to.equal(label);
    // Without covered use the same row has no known price.
    const none = { ...covered, subscription: null };
    expect(sessionFacts(row(), { ...cost, ...none })).to.include(
      'Price unknown'
    );
    expect(sessionPrice(row({ request_count: 3, ...none }))).to.equal(
      'Unpriced'
    );
  });

  it('keeps the request count without adding multiple currencies', () => {
    const cost = {
      visible: true,
      metered: true,
      estimated_cost: null,
      currency: 'MIXED',
      requests: 3,
      unpriced_requests: 1,
      spend_href: '/console/spend',
    };
    const facts = sessionFacts(row({ estimated_cost: 12.34 }), cost);
    expect(facts).to.include('Multiple currencies');
    expect(facts.join(' ')).not.to.contain('12.34');
    expect(costText(cost)).to.equal('3 model requests · Multiple currencies');
    expect(costText({ ...cost, visible: false })).not.to.contain('currencies');
  });

  it('puts the secondary buttons first and the primary last', async () => {
    await setViewport({ width: 1440, height: 900 });
    const el = await mount('?mode=replay');
    await waitUntil(() => shadow(el, '[data-testid="case-play"]'));
    const order = Array.from(
      el.shadowRoot!.querySelector('.actions')!.children
    ).map(
      (node) =>
        node.getAttribute('data-testid') ??
        node.querySelector('[data-testid]')?.getAttribute('data-testid')
    );
    expect(order).to.deep.equal(['case-open-window', 'case-more', 'case-play']);
    const link = shadow(el, '[data-testid="case-open-window"]')!;
    // Drawn as a button beside its neighbours, still a real link.
    expect(link.tagName).to.equal('A');
    expect(getComputedStyle(link).borderTopStyle).to.equal('solid');
  });

  it('reads long durations in days and leaves out an unknown controller', () => {
    const facts = sessionFacts(
      row({
        duration_seconds: 4729 * 3600 + 15 * 60,
        control: { ...row().control, controller: 'unknown' },
      })
    );
    expect(facts.join(' · ')).not.to.contain('4729h');
    expect(facts).to.include('197 days');
    expect(facts.join(' · ')).not.to.contain('Control unknown');
    expect(facts).not.to.include('You');
    expect(
      sessionFacts(
        row({
          conversation_id: ID,
          control: { ...row().control, controller: 'unknown' },
        })
      )
    ).to.include('You');
    expect(caseDuration(26 * 3600 + 120)).to.equal('1d 2h');
    expect(caseDuration(3700)).to.equal('1h 1m');
    expect(retentionText(undefined)).not.to.equal('Retention unavailable');
    expect(retentionText(undefined, true)).to.contain('did not load');
  });

  it('hands the address to the old reader when the switch is off', async () => {
    const render = sinon.stub(router, 'render').resolves();
    history.replaceState(null, '', `/console/sessions/${ID}?mode=live#x`);
    setConsoleSession({ enabled: false, permissions: null, cache });
    await fixture(html`<session-case-view></session-case-view>`);
    await waitUntil(() => render.called);
    expect(render.firstCall.args[0]).to.equal(
      `/console/runtime-sessions?mode=live&sessionId=${ID}#x`
    );
  });

  it('keeps hosted threads on their reader with the window flag', () => {
    const thread = 'thread-20000000-0000-4000-8000-000000000002';
    expect(hostedTalkPath(thread, '?window=1&mode=live&q=secret')).to.equal(
      '/console/flow-conversations/20000000-0000-4000-8000-000000000002/talk?window=1'
    );
    expect(hostedTalkPath(ID, '')).to.equal(null);
  });

  describe('Optimize in the session case', () => {
    const selection = {
      first: 1,
      through: 155,
      watermark: 201,
      model_id: 'model',
      sources: ['user', 'agent', 'system', 'developer', 'tool'],
    };
    const result = {
      generated_by: 'model',
      model_name: 'Example model',
      metered: false,
      potential_savings_tokens: 1000,
      potential_savings_usd: 99,
      analyzed_scope_total_tokens: 10000,
      estimated_optimization_cost: 0.004,
      suggestions: [
        {
          id: 'tools',
          title: 'Remove unused tools',
          description: 'Reduce repeated input.',
          evidence: ['Repeated on every turn'],
          confidence: 'high',
          expected_savings_tokens: 1000,
          expected_savings_usd: 99,
          verifiable: true,
          turns: [{ id: 'early-turn', number: 3 }],
          action: {
            type: 'scope_tools',
            params: { tool_names: ['lookup'], subject_name: 'Inventory' },
          },
        },
      ],
    };
    const data = {
      key: 'selection',
      selection,
      total: 155,
      requests: 12,
      can_generate: true,
      models: [
        {
          id: 'model',
          name: 'Example model',
          provider: 'Example',
          input_price: 1,
          output_price: 2,
        },
      ],
      result,
      result_id: 'analysis',
    };
    let calls: string[];
    let scope: () => Response;
    let confirm: () => Response;
    let poll: () => Response;
    const mode = (el: SessionCaseView, tab: string): void => {
      frame(el)!.dispatchEvent(
        new CustomEvent('case-tab', { detail: { tab } })
      );
    };
    const button = (el: SessionCaseView, label: string): HTMLElement =>
      Array.from(
        el.shadowRoot!.querySelectorAll<HTMLElement>('article sl-button')
      ).find((node) => node.textContent!.trim() === label)!;
    beforeEach(() => {
      calls = [];
      scope = () => json(data);
      poll = () => json({ status: 'failed' });
      confirm = () =>
        json({
          verification: {
            status: 'aborted_budget',
            cost_spent: 0.03,
            input_delta_tokens: 10,
            input_pct_saved: 0.1,
          },
        });
      optimizeRequest = (path: string): Response => {
        const action = path.split('/').pop()!;
        calls.push(action);
        if (action === 'scope') return scope();
        if (action === 'generate')
          return json({ job_id: 'running', status: 'pending' }, 202);
        if (action === 'running') return poll();
        if (action === 'preview')
          return json({
            turn: 3,
            provider: 'Example',
            model: 'Example model',
            cap: 0.5,
            trials: 3,
            estimate: 0.2,
            revision: 'review',
            changes: [{ name: 'lookup', before: 'Shown', after: 'Hidden' }],
          });
        if (action === 'confirm') return confirm();
        return json({ items: [], total: 0 });
      };
    });
    afterEach(() => {
      optimizeRequest = undefined;
    });

    it('preserves a zero charge and never prints missing scope spend as zero', async () => {
      scope = () =>
        json({
          ...data,
          result: {
            ...result,
            metered: true,
            estimated_optimization_cost: 0,
            potential_savings_usd: 0,
          },
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, 'article'));
      const body = shadow(el, '.analysis')!.textContent!;
      expect(body.match(/\$0\.00 est\./g)).to.have.length(2);
      expect(body).not.to.include('Unavailable est.');
    });

    it('keeps Verify beside Apply and uses touch targets at narrow widths', async () => {
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, 'article'));
      await waitUntil(() => shadow(el, 'talk-composer'));
      const dock = shadow(el, 'talk-composer')!;
      await waitUntil(() => shadow(dock, 'sl-textarea'));
      const field = shadow(dock, 'sl-textarea')!;
      expect(field.getAttribute('resize')).to.equal('none');
      expect(field.getClientRects()).to.have.length(0);
      for (const width of [390, 820, 1280, 1440]) {
        await setViewport({ width, height: width === 390 ? 844 : 900 });
        const panel = shadow(el, 'section.analysis')!;
        const verify = button(el, 'Verify savings').getBoundingClientRect();
        const apply = button(el, 'Apply').getBoundingClientRect();
        expect(panel.scrollWidth).to.be.at.most(panel.clientWidth);
        expect(verify.top).to.equal(apply.top);
        expect(verify.right).to.be.lessThan(apply.left);
        if (width < 768 || matchMedia('(pointer: coarse)').matches) {
          expect(verify.height).to.be.at.least(44);
          expect(shadow(el, '[data-inspect]')!.offsetHeight).to.be.at.least(44);
        } else {
          expect(verify.height).to.be.lessThan(44);
        }
      }
    });

    it('settles layout without a resize loop through rapid width changes', async () => {
      const loops: string[] = [];
      const record = (event: ErrorEvent): void => {
        if (/ResizeObserver loop/.test(event.message))
          loops.push(event.message);
      };
      window.addEventListener('error', record);
      try {
        const el = await mount('?mode=optimize', null, true);
        await waitUntil(() => shadow(el, 'article'));
        for (let round = 0; round < 3; round++)
          for (const width of [390, 1440, 820, 390, 1280, 1440]) {
            await setViewport({ width, height: width === 390 ? 844 : 900 });
            await new Promise((resolve) => requestAnimationFrame(resolve));
          }
        await new Promise((resolve) => setTimeout(resolve, 100));
      } finally {
        window.removeEventListener('error', record);
      }
      expect(loops).to.deep.equal([]);
    });

    it('mounts only a visible window of applied changes on demand', async () => {
      const items = Array.from({ length: 50 }, (_, i) => ({
        id: 'change-' + i,
        action_type: 'scope_tools',
        suggestion_id: 'item-' + i,
        suggestion_title: 'Change ' + i,
        applied_at: '2026-01-03T11:00:00Z',
        params: { tool_names: ['lookup'] },
      }));
      const previous = optimizeRequest!;
      optimizeRequest = (path: string): Response =>
        path.endsWith('/history')
          ? json({ total: 120, items })
          : previous(path);
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() =>
        shadow(el, '.changes-history summary')?.textContent?.includes('120')
      );
      expect(shadow(el, 'console-windowed-list')).to.equal(null);
      shadow(el, '.changes-history summary')!.click();
      await waitUntil(() => shadow(el, 'console-windowed-list'));
      const list = shadow(el, 'console-windowed-list')!;
      await waitUntil(() => shadow(list, 'session-optimization-panel'));
      expect(
        list.shadowRoot!.querySelectorAll('session-optimization-panel').length
      ).to.be.lessThan(50);
      expect(shadow(list, 'button.more')).to.exist;
    });

    it('never generates on entry or recorded playback, and separates an unmetered result', async () => {
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, 'article'));
      const body = shadow(el, '.analysis')!;
      expect(body.textContent).to.contain('Not metered');
      expect(body.textContent).to.contain('$0.0040');
      expect(body.textContent).not.to.contain('$99');
      expect(body.textContent!.indexOf('Verify savings')).to.be.lessThan(
        body.textContent!.lastIndexOf('Apply')
      );
      expect(
        el.shadowRoot!.querySelectorAll('sl-button[variant=primary]')
      ).to.have.length(1);
      expect(shadow(el, '[data-testid=case-generate]')!.textContent).to.contain(
        'Regenerate'
      );
      mode(el, 'replay');
      await el.updateComplete;
      expect(shadow(el, '[data-testid=case-play]')).to.exist;
      expect(calls.sort()).to.deep.equal(['history', 'scope']);
    });

    it('seeks to a cited turn and returns with the same composer, scope, focus and control', async () => {
      summary = () =>
        json(
          row({
            control: { ...row().control, controller: 'you', can_release: true },
          })
        );
      const el = await mount('?mode=live&turn=original', null, true);
      await waitUntil(() => shadow(el, 'talk-composer'));
      const composer = shadow(el, 'talk-composer')!;
      await waitUntil(() => shadow(composer, '[data-testid=composer-input]'));
      const draft = shadow(
        composer,
        '[data-testid=composer-input]'
      ) as HTMLElement & { value: string };
      const message = 'Keep this draft\nSecond line\nThird line';
      draft.value = message;
      draft.dispatchEvent(new CustomEvent('sl-input'));
      mode(el, 'optimize');
      await waitUntil(() => shadow(el, '[data-inspect]'));
      shadow(el, '[data-inspect]')!.click();
      await waitUntil(() =>
        shadow(el, 'session-live-transcript')?.shadowRoot?.querySelector(
          '[data-turn=early-turn]'
        )
      );
      expect(location.search).to.contain('turn=early-turn');
      expect(
        (
          shadow(el, 'session-live-transcript') as HTMLElement & {
            turnId: string;
          }
        ).turnId
      ).to.equal('early-turn');
      expect(shadow(el, 'talk-composer')).to.equal(composer);
      expect(draft.getAttribute('resize')).to.equal('auto');
      const input = shadow(draft, 'textarea')!;
      expect(input.clientHeight).to.be.greaterThan(0);
      expect(input.clientHeight).to.be.at.least(input.scrollHeight);
      expect(shadow(el, '[data-testid=case-release]')).to.exist;
      shadow(el, '.return-analysis')!.click();
      await waitUntil(
        () => el.shadowRoot!.activeElement === shadow(el, '[data-inspect]')
      );
      expect(location.search).to.contain('turn=original');
      expect(shadow(el, 'talk-composer')).to.equal(composer);
      expect(draft.value).to.equal(message);
      expect(released).to.equal(0);
    });

    it('requires fresh consent after cancel and reports the cap without a settings write', async () => {
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => button(el, 'Verify savings'));
      const verify = button(el, 'Verify savings');
      verify.focus();
      verify.click();
      const confirmButton = (): HTMLElement & { disabled: boolean } =>
        shadow(el, 'dialog [variant=primary]') as HTMLElement & {
          disabled: boolean;
        };
      await waitUntil(() => shadow(el, 'dialog input'));
      expect(confirmButton().disabled).to.equal(true);
      expect(shadow(el, 'dialog')!.textContent).to.contain('Spend cap $0.50');
      shadow(el, 'dialog input')!.click();
      await el.updateComplete;
      expect(confirmButton().disabled).to.equal(false);
      shadow(el, 'dialog')!.dispatchEvent(
        new Event('cancel', { cancelable: true })
      );
      await waitUntil(() => !shadow(el, 'dialog'));
      expect(el.shadowRoot!.activeElement).to.equal(verify);
      verify.click();
      await waitUntil(() => shadow(el, 'dialog input'));
      expect(confirmButton().disabled).to.equal(true);
      expect(calls).not.to.include('confirm');
      shadow(el, 'dialog input')!.click();
      await el.updateComplete;
      confirmButton().click();
      await waitUntil(() =>
        shadow(el, 'article')?.textContent?.includes('Stopped at the cap.')
      );
      expect(shadow(el, 'article')!.textContent).to.contain('$0.03');
      expect(calls.filter((action) => action === 'confirm')).to.have.length(1);
    });

    it('starts with no tools selected and keeps a refused edit unapplied', async () => {
      confirm = () => json({ detail: 'Permission changed.' }, 403);
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => button(el, 'Apply'));
      button(el, 'Apply').click();
      await waitUntil(() => shadow(el, 'dialog[open]'));
      expect(
        shadow(el, 'dialog [variant=primary]')!.hasAttribute('disabled')
      ).to.equal(true);
      expect(calls).not.to.include('preview');
      shadow(el, 'dialog input')!.click();
      await waitUntil(() =>
        shadow(el, 'dialog')!.textContent?.includes('Hidden')
      );
      shadow(el, 'dialog [variant=primary]')!.click();
      await waitUntil(() => shadow(el, 'dialog [role=alert]'));
      expect(shadow(el, 'dialog')!.textContent).to.contain(
        'Permission changed.'
      );
      expect(button(el, 'Apply')).to.exist;
    });

    it('resumes one job across mode changes, retries only by gesture and keeps scope edits visible', async () => {
      scope = () => json({ ...data, result: null, result_id: null });
      const el = await mount('?mode=optimize', null, true);
      const generate = (): HTMLElement =>
        shadow(el, '[data-testid=case-generate]')!;
      await waitUntil(() => shadow(el, '.fields input'));
      expect(calls).not.to.include('generate');
      const field = shadow(el, '.fields input') as HTMLInputElement;
      field.focus();
      field.value = '10';
      field.dispatchEvent(new Event('input'));
      await el.updateComplete;
      expect(shadow(el, 'details.scope')!.hasAttribute('open')).to.equal(true);
      await waitUntil(
        () => calls.filter((action) => action === 'scope').length === 2
      );
      await waitUntil(() => !generate().hasAttribute('disabled'));
      generate().click();
      generate().click();
      await waitUntil(() => calls.includes('generate'));
      mode(el, 'live');
      await el.updateComplete;
      mode(el, 'optimize');
      await el.updateComplete;
      window.dispatchEvent(new Event('online'));
      await waitUntil(
        () => generate()?.textContent?.trim() === 'Retry',
        'did not resume polling',
        { timeout: 4000 }
      );
      expect(calls.filter((action) => action === 'generate')).to.have.length(1);
      poll = () => json({ status: 'succeeded' });
      scope = () => json(data);
      generate().click();
      await waitUntil(() => shadow(el, 'article'), 'did not show result', {
        timeout: 4000,
      });
      expect(calls.filter((action) => action === 'generate')).to.have.length(2);
    });

    it('hides unsupported verification and discards results when a model becomes ineligible', async () => {
      scope = () =>
        json({
          ...data,
          result: {
            ...result,
            suggestions: [{ ...result.suggestions[0], verifiable: false }],
          },
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, 'article'));
      expect(button(el, 'Verify savings')).to.equal(undefined);
      expect(button(el, 'Apply')).to.exist;
      scope = () =>
        json({ detail: 'Choose a model that supports analysis.' }, 422);
      window.dispatchEvent(new Event('online'));
      await waitUntil(() => shadow(el, '[role=alert]'));
      expect(shadow(el, 'article')).to.equal(null);
      scope = () => json(data);
      shadow(el, '[role=alert] button')!.click();
      await waitUntil(() => shadow(el, 'article'));
      expect(button(el, 'Verify savings')).to.exist;
      expect(calls).not.to.include('generate');
    });

    it('names the field at fault and keeps Generate off until it is fixed', async () => {
      scope = () => json({ ...data, result: null, result_id: null });
      const el = await mount('?mode=optimize', null, true);
      const generate = (): HTMLElement =>
        shadow(el, '[data-testid=case-generate]')!;
      await waitUntil(() => shadow(el, '.fields input'));
      const problem = (): string =>
        shadow(el, '[data-problem]')?.textContent?.trim() ?? '';
      const at = (): string =>
        shadow(el, '[data-problem]')?.getAttribute('data-problem') ?? '';
      const [from, through] = Array.from(
        el.shadowRoot!.querySelectorAll<HTMLInputElement>('.fields input')
      );
      const type = async (input: HTMLInputElement, value: string) => {
        input.value = value;
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
      };
      await type(through, '200');
      expect(at()).to.equal('through');
      expect(problem()).to.contain('This session has 155 turns');
      expect(problem()).to.contain('1 to 155');
      expect(through.getAttribute('aria-invalid')).to.equal('true');
      expect(through.getAttribute('aria-describedby')).to.equal(
        'analysis-problem'
      );
      expect(generate().hasAttribute('disabled')).to.equal(true);
      await type(through, '5');
      await type(from, '10');
      expect(at()).to.equal('first');
      expect(problem()).to.equal('From must not be after Through.');
      expect(from.getAttribute('aria-invalid')).to.equal('true');
      await type(from, '1');
      for (const box of Array.from(
        el.shadowRoot!.querySelectorAll<HTMLInputElement>(
          '[aria-label=Sources] input'
        )
      )) {
        box.click();
        await el.updateComplete;
      }
      expect(at()).to.equal('sources');
      expect(problem()).to.equal('Tick at least one source.');
      expect(generate().hasAttribute('disabled')).to.equal(true);
      expect(calls).not.to.include('generate');
    });

    it('keeps the range line consistent with the range message', async () => {
      scope = () => json({ ...data, result: null, result_id: null });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '.fields input'));
      const [from, through] = Array.from(
        el.shadowRoot!.querySelectorAll<HTMLInputElement>('.range input')
      );
      const type = async (input: HTMLInputElement, value: string) => {
        input.value = value;
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
      };
      const line = (): string =>
        shadow(el, '.analysis .line [role=status]')!.textContent!.replace(
          /\s+/g,
          ' '
        );
      await type(through, '900');
      // Past the end: no impossible "Turns 1 to 900 of 155".
      expect(line()).to.contain('Range to fix · 155 turns in this session');
      expect(line()).not.to.contain('to 900');
      // The message sits with From and Through, not under Model.
      expect(shadow(el, '.range [data-problem]')).to.exist;
      await type(through, '2');
      await type(from, '3');
      expect(line()).not.to.contain('Turns 3 to 2');
      expect(shadow(el, '.range [data-problem]')!.textContent).to.contain(
        'From must not be after Through.'
      );
      await type(from, '1');
      expect(line()).to.contain('Turns 1 to 2 of 155');
      expect(shadow(el, '[data-problem]')).to.equal(null);
    });

    it('writes large turn numbers the same way in every line', async () => {
      scope = () =>
        json({
          ...data,
          total: 3393,
          selection: { ...selection, first: 1, through: 3393 },
          result: null,
          result_id: null,
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '.range input'));
      const big = (3393).toLocaleString();
      expect(
        shadow(el, '.analysis .line [role=status]')!.textContent
      ).to.contain(`Turns 1 to ${big} of ${big}`);
      const through =
        el.shadowRoot!.querySelectorAll<HTMLInputElement>('.range input')[1]!;
      through.value = '5000';
      through.dispatchEvent(new Event('input'));
      await el.updateComplete;
      expect(shadow(el, '[data-problem]')!.textContent).to.contain(
        `This session has ${big} turns; try 1 to ${big}.`
      );
    });

    for (const status of [0, 403]) {
      it('handles a failed fitted read with status ' + status, async () => {
        let first = true;
        scope = () => {
          if (first) {
            first = false;
            return json({
              ...data,
              result: null,
              result_id: null,
              too_large: true,
              fits_through: 40,
            });
          }
          if (status) return json({}, status);
          throw new TypeError('Failed to fetch');
        };
        const el = await mount('?mode=optimize', null, true);
        await waitUntil(() =>
          status ? cache.disposed : !!shadow(el, '.analysis [role=alert]')
        );
        expect(!!shadow(el, '[data-fit]')).to.equal(status === 0);
        expect(calls).not.to.include('generate');
      });
    }

    it('starts on the server fitted range and retains the snapshot', async () => {
      scopeBodies = [];
      scope = () =>
        json({
          ...data,
          result: null,
          result_id: null,
          ...(scopeBodies.length === 1
            ? { too_large: true, fits_through: 40 }
            : { selection: { ...selection, through: 40 } }),
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() =>
        shadow(el, '.analysis [role=status]')?.textContent?.includes(
          'Turns 1 to 40'
        )
      );
      expect(scopeBodies).to.deep.equal([{}, { ...selection, through: 40 }]);
      expect(shadow(el, '[data-problem]')).to.equal(null);
    });

    it('states the size limit and offers a range that fits', async () => {
      scope = () =>
        json({
          ...data,
          result: null,
          result_id: null,
          too_large: true,
          fits_through: 40,
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '[data-problem]'));
      const text = shadow(el, '[data-problem]')!.textContent!;
      expect(text).to.contain('Up to about 40 turns');
      expect(text).to.contain('try 1 to 40');
      expect(
        shadow(el, '[data-testid=case-generate]')!.hasAttribute('disabled')
      ).to.equal(true);
      scope = () =>
        json({
          ...data,
          selection: { ...selection, through: 40 },
          result: null,
          result_id: null,
        });
      (shadow(el, '[data-fit]') as HTMLElement).click();
      await waitUntil(() =>
        shadow(el, '.analysis [role=status]')?.textContent?.includes(
          'Turns 1 to 40'
        )
      );
      await waitUntil(() => !shadow(el, '[data-problem]'));
    });

    it('does not blame a single turn when the server omits the fit', async () => {
      scope = () =>
        json({ ...data, result: null, result_id: null, too_large: true });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '[data-problem]'));
      expect(shadow(el, '[data-problem]')!.textContent).to.contain(
        'Choose fewer turns'
      );
      expect(shadow(el, '[data-fit]')).not.to.exist;
      expect(calls).not.to.include('generate');
    });

    it('tells a turn too large alone, no captured requests and a lost connection apart', async () => {
      scope = () =>
        json({
          ...data,
          selection: { ...selection, first: 9 },
          result: null,
          result_id: null,
          too_large: true,
          fits_through: 8,
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '[data-problem]'));
      expect(shadow(el, '[data-problem]')!.textContent).to.contain(
        'Turn 9 alone'
      );
      scope = () =>
        json({ ...data, requests: 0, result: null, result_id: null });
      window.dispatchEvent(new Event('online'));
      await waitUntil(() =>
        shadow(el, '[data-problem]')?.textContent?.includes('No captured')
      );
      expect(shadow(el, '[data-problem]')!.textContent).to.contain(
        'turns 1 to 155'
      );
      scope = () => {
        throw new TypeError('Failed to fetch');
      };
      window.dispatchEvent(new Event('online'));
      await waitUntil(() => shadow(el, '.analysis [role=alert]'));
      const alert = shadow(el, '.analysis [role=alert]')!.textContent!;
      expect(alert).not.to.contain('Failed to fetch');
      expect(alert).to.contain('Couldn’t reach Preloop');
      // It says what could not be read before why.
      expect(alert.trim()).to.match(/^Couldn’t read the turns to analyze\. /);
      expect(calls).not.to.include('generate');
    });

    it('names missing model access, hides generation from readers and clears stale evidence', async () => {
      scope = () =>
        json({
          ...data,
          models: [],
          selection: { ...selection, model_id: null },
          result: null,
        });
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, '.fields'));
      expect(shadow(el, '.analysis')!.textContent).to.contain('Choose a model');
      expect(
        shadow(el, '[data-testid=case-generate]')!.hasAttribute('disabled')
      ).to.equal(true);
      scope = () => json({ ...data, can_generate: false });
      window.dispatchEvent(new Event('online'));
      await waitUntil(() => shadow(el, 'article'));
      expect(shadow(el, '[data-testid=case-generate]')).to.equal(null);
      scope = () => json({}, 403);
      window.dispatchEvent(new Event('online'));
      await waitUntil(() => shadow(el, '[role=alert]'));
      expect(shadow(el, 'article')).to.equal(null);
      expect(calls).not.to.include('generate');
    });
  });

  const CONV = '20000000-0000-4000-8000-000000000002';
  const THREAD = 'thread-' + CONV;
  const hostedRow = (overrides: Partial<SessionRow> = {}) =>
    row({
      id: THREAD,
      runtime_session_id: null,
      conversation_id: CONV,
      agent_id: null,
      agent_kind: null,
      agent_name: null,
      flow_id: 'f0000000-0000-4000-8000-00000000000f',
      terminal_location: null,
      title: 'Check refund retries',
      display_title: 'Check refund retries',
      control: {
        ...row().control,
        controller: 'unknown',
        owner: true,
        remaining_turns: 9,
      },
      ...overrides,
    });
  const thread = (state = 'waiting') => ({
    id: CONV,
    flow_id: 'f0000000-0000-4000-8000-00000000000f',
    owner_user_id: 'u1',
    execution_id: null,
    state,
    notice: '',
    can_write: true,
    flow_name: 'Example flow',
    turns: 1,
    max_turns: 10,
    idle_deadline: null,
    messages: [],
  });
  const mountAt = async (
    id: string,
    permissions: string[] | null
  ): Promise<SessionCaseView> => {
    history.replaceState(null, '', `/console/sessions/${id}?mode=live`);
    setConsoleSession({ enabled: true, permissions, cache });
    const el = await fixture<SessionCaseView>(
      html`<session-case-view></session-case-view>`
    );
    await waitUntil(
      () => !!frame(el)?.heading || !!frame(el)?.noAccess,
      'no case'
    );
    return el;
  };

  it('keeps owner admission when a hosted conversation binds a runtime', () => {
    const bound = hostedRow({ runtime_session_id: ID });
    expect(isHostedThread(bound)).to.equal(true);
    expect(
      hostedReadOnlyReason(bound, ['execute_flows'], thread() as never)
    ).to.equal('');
    bound.control.owner = false;
    expect(
      hostedReadOnlyReason(bound, ['execute_flows'], thread() as never)
    ).to.contain('started');
  });

  it('explains who can unblock a session', () => {
    const blocked = row();
    blocked.control.delivery = 'blocked';
    blocked.control.blocked_reason = 'ownership';
    expect(readOnlyReason(blocked, null, null)).to.contain('Resume');
    blocked.control.controller = 'other';
    expect(readOnlyReason(blocked, null, null)).to.contain('release');
  });

  it('opens a hosted thread in Live without leaving for the old reader', async () => {
    const render = sinon.spy(router, 'render');
    summary = () => json(hostedRow());
    const posts: Array<Record<string, unknown>> = [];
    let fail = true;
    extra = (url, init) => {
      if (url.pathname === '/api/v1/features')
        return json({ features: { preloop_agent: true } });
      if (url.pathname === `/api/v1/agent/conversations/${CONV}/events`)
        return json({
          conversation_id: CONV,
          revision: 'one',
          holds: [],
          messages: [],
          changes: [],
        });
      if (url.pathname === `/api/v1/flow-conversations/${CONV}`)
        return json({ ...thread(), builtin_agent: true });
      if (url.pathname === `/api/v1/flow-conversations/${CONV}/messages`) {
        posts.push(JSON.parse(String(init?.body)));
        if (fail) {
          fail = false;
          return json({ detail: 'Busy, try again.' }, 409);
        }
        return json(thread('working'));
      }
      return null;
    };
    const el = await mountAt(THREAD, [
      'view_runtime_sessions',
      'execute_flows',
      'view_ai_models',
    ]);
    try {
      await waitUntil(() => shadow(el, 'talk-composer'), 'no hosted composer');
      expect(render.called).to.equal(false);
      expect(location.pathname).to.equal('/console/sessions/' + THREAD);
      expect(frame(el)!.tabs.map((tab) => tab.id)).to.deep.equal(['live']);
      const transcript = shadow(
        el,
        'session-live-transcript'
      ) as HTMLElement & {
        conversationId: string;
        sessionId: string;
      };
      expect(transcript.conversationId).to.equal(CONV);
      expect(transcript.sessionId).to.equal('');
      // The agent panel's activity mounts on the canonical thread identity.
      await waitUntil(() => shadow(el, 'preloop-agent-activity'));
      await customElements.whenDefined('preloop-agent-activity');
      expect(
        (
          shadow(el, 'preloop-agent-activity') as HTMLElement & {
            person: string;
          }
        ).person
      ).to.equal('operator');
      expect(shadow(el, 'agent-dictation')).to.exist;
      // The person may use the account's speech model: the opt-in server
      // path is offered in hosted dictation too.
      expect(
        (
          shadow(el, 'agent-dictation') as HTMLElement & {
            serverTranscription: boolean;
          }
        ).serverTranscription
      ).to.equal(true);
      expect(
        (shadow(el, 'talk-composer') as HTMLElement & { dictate: unknown })
          .dictate
      ).to.be.a('function');
      expect(
        shadow(el, 'preloop-agent-activity')!.getAttribute('conversation-id')
      ).to.equal(CONV);
      // No takeover: no Release, no takeover notice, no Agent Control read.
      expect(shadow(el, '[data-testid="case-release"]')).to.equal(null);
      expect(shadow(el, '[data-testid="takeover-notice"]')).to.equal(null);
      await waitUntil(() => frame(el)!.facts.includes('1 of 10 turns'));
      const composer = shadow(el, 'talk-composer') as HTMLElement & {
        sendMessage: (text: string, source?: string) => Promise<void>;
      };
      // A failed send keeps its request id for the retry of the same text.
      let failed = false;
      try {
        await composer.sendMessage('Check retries', 'voice');
      } catch {
        failed = true;
      }
      expect(failed).to.equal(true);
      await composer.sendMessage('Check retries', 'voice');
      expect(posts).to.have.length(2);
      expect(posts[0].request_id).to.equal(posts[1].request_id);
      expect(posts[1]).to.include({
        message: 'Check retries',
        input_source: 'voice',
      });
      const paths = (window.fetch as sinon.SinonStub)
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin).pathname);
      expect(paths.some((path) => path.includes('/control'))).to.equal(false);
      expect(paths.some((path) => path.endsWith('/events'))).to.be.true;
      cache.dispose();
      await el.updateComplete;
      expect(
        shadow(el, 'talk-composer,agent-dictation,preloop-agent-activity')
      ).to.equal(null);
      expect(document.title).not.to.contain('Check refund retries');
    } finally {
      render.restore();
    }
  });

  for (const builtin of [false, true]) {
    it(
      'keeps agent controls off for ordinary or disabled threads (built-in=' +
        builtin +
        ')',
      async () => {
        summary = () => json(hostedRow());
        let eventReads = 0;
        extra = (url) => {
          if (url.pathname === '/api/v1/features')
            return json({ features: { preloop_agent: !builtin } });
          if (url.pathname.endsWith('/events')) eventReads++;
          return url.pathname === `/api/v1/flow-conversations/${CONV}`
            ? json({ ...thread(), builtin_agent: builtin })
            : null;
        };
        const el = await mountAt(THREAD, [
          'view_runtime_sessions',
          'execute_flows',
        ]);
        await waitUntil(() => frame(el)!.facts.includes('1 of 10 turns'));
        expect(shadow(el, 'talk-composer')).to.exist;
        expect(shadow(el, 'preloop-agent-activity,agent-dictation')).to.equal(
          null
        );
        expect(eventReads).to.equal(0);
      }
    );
  }

  it('clears a hosted case on a revoked thread read', async () => {
    summary = () => json(hostedRow());
    extra = (url) =>
      url.pathname === `/api/v1/flow-conversations/${CONV}`
        ? json({}, 403)
        : null;
    const el = await mountAt(THREAD, [
      'view_runtime_sessions',
      'execute_flows',
    ]);
    await waitUntil(() => !!frame(el)?.noAccess);
    expect(
      shadow(el, 'session-live-transcript,talk-composer,preloop-agent-activity')
    ).to.equal(null);
  });

  it('explains a read-only hosted thread instead of a composer', async () => {
    summary = () =>
      json(hostedRow({ control: { ...hostedRow().control, owner: false } }));
    extra = (url) =>
      url.pathname === `/api/v1/flow-conversations/${CONV}`
        ? json(thread())
        : null;
    const el = await mountAt(THREAD, [
      'view_runtime_sessions',
      'execute_flows',
    ]);
    await waitUntil(() => shadow(el, '[data-testid="read-only-reason"]'));
    expect(shadow(el, 'talk-composer')).to.equal(null);
    expect(
      shadow(el, '[data-testid="read-only-reason"]')!.textContent
    ).to.contain('Only the person who started this conversation');
    expect(
      hostedReadOnlyReason(hostedRow(), ['view_runtime_sessions'], null)
    ).to.contain('permission to run flows');
    expect(sessionTabs(true, true).map((tab) => tab.id)).to.deep.equal([
      'live',
    ]);
  });

  const evidence = () => ({
    kind: 'session',
    id: ID,
    asked_by: {
      person: 'Example member',
      person_hidden: false,
      connection: 'Claude Code',
      sign_in: 'Agent sign-in',
      missing: false,
    },
    rules: {
      total: 2,
      pending: 1,
      approved: 1,
      declined: 0,
      other: 0,
      rows: [
        {
          id: 'r1',
          tool_name: 'create_refund',
          server_name: 'payments',
          rule_name: 'Refunds over 100',
          status: 'pending',
          requested_at: null,
          href: '/console/approvals/r1',
        },
      ],
      can_open: true,
      href: '/console/inbox?tab=decided',
    },
    result: {
      state: 'live',
      ended_at: null,
      stop_reason: null,
      summary: 'Checked refund retries.',
      run_status: null,
      run_href: null,
    },
    cost: {
      visible: true,
      estimated_cost: 0.25,
      currency: 'USD',
      requests: 2,
      unpriced_requests: 1,
      metered: true,
      spend_href: '/console/spend',
    },
    record: {
      retention_days: 90,
      retention_class: 'evidence',
      can_open: true,
      events: [],
      more: false,
      missing: true,
      href: '/console/audit?q=' + ID,
    },
  });

  for (const search of ['?mode=replay', '?mode=live&replay=timeline']) {
    it('passes a fresh case veto to the pinned reader ' + search, async () => {
      const current = evidence();
      extra = (url) =>
        url.pathname.includes('/cases/session/') ? json(current) : null;
      const el = await mount(search);
      const observer = () =>
        shadow(el, 'preloop-session-observer') as HTMLElement & {
          hideCost: boolean;
        };
      await waitUntil(() => observer()?.hideCost === false);
      current.cost.visible = false;
      el['refresh']();
      await waitUntil(() => observer().hideCost === true);
      expect(frame(el)!.facts.join(' ')).not.to.include('$');
      expect(
        shadow(el, 'session-case-blocks')!.shadowRoot!.querySelector(
          'a[href="/console/spend"]'
        )
      ).to.equal(null);
    });
  }

  it('rechecks both the case and the Live window when reattached', async () => {
    let cases = 0;
    let windows = 0;
    extra = (url) => {
      if (url.pathname.includes('/cases/session/')) {
        cases++;
        return json(evidence());
      }
      if (url.pathname.endsWith('/turns')) {
        windows++;
        return json({
          items: [],
          total: 0,
          watermark: 0,
          cost_withheld: false,
        });
      }
      return null;
    };
    const el = await mount();
    await waitUntil(
      () => windows > 0 && frame(el)!.facts.join(' ').includes('0.25')
    );
    const parent = el.parentElement!;
    const seen = [cases, windows];
    el.remove();
    parent.append(el);
    await waitUntil(
      () => cases > seen[0]! && windows > seen[1]!,
      'readers did not resume'
    );
    await waitUntil(() => frame(el)!.facts.join(' ').includes('0.25'));
  });

  it('withdraws case spend on an empty Live veto while keeping the transcript', async () => {
    let refused = false;
    extra = (url) =>
      url.pathname.includes('/cases/session/')
        ? json(evidence())
        : url.pathname.endsWith('/turns')
          ? json({ items: [], total: 0, watermark: 0, cost_withheld: refused })
          : null;
    const el = await mount();
    await waitUntil(() => frame(el)!.facts.join(' ').includes('0.25'));
    const reader = el['transcript']!;
    refused = true;
    await reader.delta();
    await el.updateComplete;
    expect(frame(el)!.facts.join(' ')).not.to.include('$');
    expect(el['transcript']).to.equal(reader);
    expect(
      shadow(el, 'session-case-blocks')!.shadowRoot!.textContent
    ).not.to.include('0.25');
  });

  it('keeps spend hidden after a newer refusal beats a late case response', async () => {
    const current = evidence();
    extra = (url) =>
      url.pathname.includes('/cases/session/') ? json(current) : null;
    const el = await mount();
    await waitUntil(() => frame(el)!.facts.join(' ').includes('0.25'));
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const read = (window.fetch as sinon.SinonStub).withArgs(
      sinon.match(/\/cases\/session\//)
    );
    read.returns(pending);
    const before = read.callCount;
    el['refresh']();
    await waitUntil(() => read.callCount > before);
    read.callsFake(async () =>
      json({ ...current, cost: { ...current.cost, visible: false } })
    );
    expect(frame(el)!.facts.join(' ')).not.to.include('$');
    el['refresh']();
    await waitUntil(() => el['caseData']?.cost.visible === false);
    finish(json(current));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(frame(el)!.facts.join(' ')).not.to.include('$');
    expect(el['caseData']?.cost.visible).to.equal(false);
  });

  it('keeps case spend closed on missing decisions or a frame denial', async () => {
    expect(sessionFacts(row()).join(' ')).not.to.include('$');
    extra = (url) =>
      url.pathname.includes('/cases/session/') ? json(evidence()) : null;
    const el = await mount('?mode=live', ['view_runtime_sessions']);
    await waitUntil(() => !!el['caseData']);
    expect(frame(el)!.facts.join(' ')).not.to.include('$');
    expect(
      shadow(el, 'session-case-blocks')!.shadowRoot!.textContent
    ).not.to.include('0.25');
  });

  it('shows Asked by, Rules evaluated, Result, Cost and Record', async () => {
    extra = (url) =>
      url.pathname.includes('/cases/session/') ? json(evidence()) : null;
    const el = await mount();
    const blocks = shadow(el, 'session-case-blocks')!;
    expect(blocks.getAttribute('slot')).to.equal('case-blocks');
    await waitUntil(() =>
      (blocks.shadowRoot?.textContent ?? '').includes('Example member')
    );
    const body = blocks.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    for (const title of [
      'Asked by',
      'Rules evaluated',
      'Result',
      'Cost',
      'Record',
    ])
      expect(body).to.contain(title);
    expect(body).to.contain('Example member · Claude Code · Agent sign-in');
    expect(body).to.contain('2 held calls · 1 approved · 1 waiting');
    const price = '≥ ' + formatEstimate(0.25, 'USD') + ' est.';
    expect(body).to.contain(price + ' · 2 model requests');
    // The header states the same figure as the Cost block, from the same
    // read, even where the list row priced it differently.
    await waitUntil(() => frame(el)!.facts.includes(price));
    expect(frame(el)!.facts.join(' ')).not.to.contain('0.0123');
    // Retention is stated once: in Record, not again under the body.
    expect(shadow(frame(el)!, '[data-testid="record-line"]')).to.equal(null);
    expect(body.match(/Kept for 90 days/g)).to.have.length(1);
    expect(body).to.contain('lower bound');
    expect(body).to.contain('No audit events name this session yet.');
    expect(blocks.shadowRoot!.querySelector('a[href="/console/approvals/r1"]'))
      .to.exist;
  });

  it('keeps the worker link still while the wide case facts arrive', async () => {
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/\/cases\/session\//))
      .returns(pending);
    const el = await mount();
    const blocks = shadow(el, 'session-case-blocks')!;
    const link = shadow(frame(el)!, 'a[href*="worker-results"]')!;
    await waitUntil(() => !!shadow(blocks, '[data-skeleton-row]'));
    const top = link.getBoundingClientRect().top;
    finish(
      json({
        kind: 'session',
        id: ID,
        asked_by: {
          person_hidden: true,
          connection: 'Command line',
          sign_in: 'Account',
        },
        rules: { total: 0, rows: [] },
        result: { state: 'live', summary: 'Review in progress.' },
        cost: {
          visible: true,
          metered: true,
          estimated_cost: 0.02,
          unpriced_requests: 0,
          requests: 2,
          currency: 'USD',
          spend_href: '/console/spend',
        },
        record: {
          retention_days: 90,
          can_open: true,
          events: [],
          href: '/console/audit',
        },
      })
    );
    await waitUntil(
      () => !!shadow(blocks, '[data-testid=session-record-link]')
    );
    expect(link.getBoundingClientRect().top).to.equal(top);
  });

  it('keeps the transcript when the case blocks cannot load', async () => {
    const el = await mount();
    const blocks = shadow(el, 'session-case-blocks')!;
    await waitUntil(() =>
      (blocks.shadowRoot?.textContent ?? '').includes('could not load')
    );
    expect(frame(el)!.noAccess).to.equal('');
  });

  for (const width of [390, 640]) {
    it(`centers More and returns focus there after New session at ${width}px`, async () => {
      await setViewport({ width, height: 800 });
      extra = (url) =>
        url.pathname === '/api/v1/agents'
          ? json({ items: [], total: 0 })
          : null;
      const el = await mount('?window=1&mode=live');
      // More waits behind Details while the phone header is compact.
      frame(el)!.dispatchEvent(new CustomEvent('case-expand'));
      await el.updateComplete;
      const more = shadow(el, '[data-testid=case-more]')!;
      const base = shadow(more, '[part=base]')!.getBoundingClientRect();
      const label = shadow(more, '[part=label]')!.getBoundingClientRect();
      expect(base.height).to.be.at.least(44);
      expect(label.y + label.height / 2).to.be.closeTo(
        base.y + base.height / 2,
        1
      );
      more.focus();
      shadow(el, '[data-testid=case-new-session]')!.click();
      const dialog = shadow(el, 'session-new-dialog')!;
      await waitUntil(() => !!dialog.shadowRoot!.activeElement);
      await sendKeys({ press: 'Escape' });
      await waitUntil(() => el.shadowRoot!.activeElement === more);
      expect(dialog.hasAttribute('open')).to.be.false;
    });
  }

  it('opens New session from More without sending or claiming', async () => {
    extra = (url) =>
      url.pathname === '/api/v1/agents'
        ? json({
            items: [
              {
                ...agent,
                supports_new_session: true,
                lifecycle_state: 'active',
              },
              {
                ...agent,
                id: 'b0000000-0000-4000-8000-00000000000b',
                display_name: 'Read only',
                control_enabled: false,
                lifecycle_state: 'active',
              },
            ],
            total: 2,
          })
        : null;
    const el = await mount('?mode=live', [
      'view_runtime_sessions',
      'control_managed_agent',
    ]);
    shadow(el, '[data-testid="case-new-session"]')!.click();
    const dialog = shadow(el, 'session-new-dialog') as HTMLElement & {
      open: boolean;
    };
    await waitUntil(() =>
      dialog.shadowRoot?.querySelector('[data-testid="new-session-agent"]')
    );
    expect(dialog.open).to.equal(true);
    const options = [...dialog.shadowRoot!.querySelectorAll('option')].map(
      (option) => option.textContent!.trim()
    );
    // Only permitted targets: the agent without control is not offered.
    expect(options).to.deep.equal(['Claude Code']);
    const writes = (window.fetch as sinon.SinonStub)
      .getCalls()
      .filter(
        (call) => (call.args[1] as RequestInit | undefined)?.method === 'POST'
      );
    expect(writes).to.have.length(0);
    // A started session opens its own case.
    const go = sinon.stub(Router, 'go').returns(true);
    try {
      dialog.shadowRoot!.querySelector('talk-composer')!.dispatchEvent(
        new CustomEvent('talk-message-sent', {
          detail: { response: {} },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(() =>
        dialog.shadowRoot!.querySelector('[data-testid="new-session-waiting"]')
      );
      expect(
        dialog.shadowRoot!.querySelector('[data-testid="new-session-waiting"]')!
          .textContent
      ).to.contain(NEW_SESSION_WAITING);
      dialog.shadowRoot!.querySelector('talk-composer')!.dispatchEvent(
        new CustomEvent('talk-message-sent', {
          detail: { response: { target_session_id: 'new-session-1' } },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(() => go.called);
      expect(go.firstCall.args[0]).to.equal(
        '/console/sessions/new-session-1?mode=live'
      );
      expect(dialog.open).to.equal(false);
    } finally {
      go.restore();
    }
  });

  it('offers no New session without permission to control an agent', async () => {
    const el = await mount('?mode=live', ['view_runtime_sessions']);
    expect(shadow(el, '[data-testid="case-new-session"]')).to.equal(null);
    expect(shadow(el, 'session-new-dialog')).to.equal(null);
  });

  describe('the first load', () => {
    const paths = (): string[] =>
      (window.fetch as sinon.SinonStub).args.map(
        ([input]) => new URL(String(input), location.origin).pathname
      );
    const count = (path: string): number =>
      paths().filter((item) => item === path).length;
    const open = async (id: string, search = ''): Promise<SessionCaseView> => {
      history.replaceState(null, '', '/console/sessions/' + id + search);
      setConsoleSession({ enabled: true, permissions: null, cache });
      return fixture<SessionCaseView>(
        html`<session-case-view></session-case-view>`
      );
    };
    const DETAIL = '/api/v1/runtime-sessions/' + ID;
    const CASE = '/api/v1/cases/session/';

    it('asks for the summary, the blocks and the transcript together', async () => {
      const held = Promise.withResolvers<Response>();
      summary = () => json(row({ state: 'ended' }));
      extra = (url) =>
        url.pathname === DETAIL
          ? json({ session: { ...row(), id: ID }, related_sessions: [] })
          : url.pathname === '/api/v1/sessions/resolve'
            ? (held.promise as unknown as Response)
            : url.pathname === CASE + ID
              ? json(evidence())
              : null;
      const el = await open(ID);
      await waitUntil(() => count(DETAIL) && count(CASE + ID));
      // Nothing shows before the summary confirms that this person may look.
      expect(frame(el)?.heading ?? '').to.equal('');
      expect(shadow(el, 'preloop-session-observer')).to.equal(null);
      held.resolve(json(row({ state: 'ended' })));
      await waitUntil(() => frame(el)?.heading);
      await waitUntil(() => paths().some((path) => path.endsWith('/activity')));
      expect(
        paths()
          .filter((path) => path === DETAIL || path === CASE + ID)
          .sort()
      ).to.deep.equal([CASE + ID, DETAIL]);
    });

    it('reads the transcript again when the early read failed', async () => {
      summary = () => json(row({ state: 'ended' }));
      let reads = 0;
      extra = (url) =>
        url.pathname === DETAIL
          ? ++reads === 1
            ? json({ detail: 'Busy' }, 500)
            : json({ session: { ...row(), id: ID }, related_sessions: [] })
          : null;
      await open(ID);
      await waitUntil(() => paths().some((path) => path.endsWith('/activity')));
      expect(reads).to.equal(2);
    });

    it('does not read the detail that Live does not open with', async () => {
      await open(ID, '?mode=live');
      await waitUntil(() => count(CASE + ID));
      expect(count(DETAIL)).to.equal(0);
    });

    for (const [what, address, detail] of [
      ['an exact id', ID, true],
      [
        'an id in capitals',
        ID.toUpperCase().replace('10420000', 'ABCDEF00'),
        true,
      ],
      ['a thread alias', 'thread-' + ID, false],
      ['something else', 'latest', false],
    ] as const) {
      it('lets the summary resolve ' + what, async () => {
        await open(address);
        await waitUntil(() => resolves > 0);
        const [input] = (window.fetch as sinon.SinonStub).args.find(([url]) =>
          String(url).includes('/sessions/resolve')
        )!;
        expect(
          new URL(String(input), location.origin).searchParams.get('session_id')
        ).to.equal(address);
        expect(count(CASE + address)).to.equal(1);
        expect(
          paths().some((path) => path === '/api/v1/runtime-sessions/' + address)
        ).to.equal(detail);
      });

      for (const status of [403, 404]) {
        it(`shows nothing of ${what} after ${status}`, async () => {
          summary = () => json({ detail: 'Not found' }, status);
          // Even an answer that slipped through must not reach the screen.
          extra = (url) =>
            url.pathname.startsWith('/api/v1/runtime-sessions/')
              ? json({ session: { ...row(), id: ID }, related_sessions: [] })
              : null;
          const el = await open(address);
          await waitUntil(() => frame(el)?.noAccess);
          expect(shadow(el, 'preloop-session-observer')).to.equal(null);
          expect(shadow(el, 'session-live-transcript')).to.equal(null);
          expect(el.shadowRoot!.textContent).not.to.contain(
            'Check refund retries'
          );
        });
      }
    }
  });
});
