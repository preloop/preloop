import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { consoleRouteLoadingRenderer } from '../../console-loading';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type { SessionRow } from '../../session-reader-api';
import { resetSessionWindowsForTests } from '../../utils/session-window';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import {
  controllerLabel,
  EMPTY_SESSION,
  hostedTalkPath,
  NO_ACCESS,
  readOnlyReason,
  sessionFacts,
  sessionTabs,
  TAKEOVER_NOTICE,
  type SessionCaseView,
} from './session-case-view';
import './session-case-view';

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
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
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
    expect(frame(el)!.facts).to.include('Est. $0.0123');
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

  it('marks an empty session and names missing facts', async () => {
    summary = () =>
      json(row({ turn_count: 0, model: null, estimated_cost: null }));
    const el = await mount();
    expect(frame(el)!.empty).to.equal(EMPTY_SESSION);
    expect(
      sessionFacts(row({ model: null, estimated_cost: null }))
    ).to.include.members(['Model not reported', 'Cost not metered']);
    expect(controllerLabel(row())).to.equal('Local session');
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
});
