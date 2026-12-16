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
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (optimizeRequest && url.pathname.includes('/optimizations/'))
        return optimizeRequest(url.pathname);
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

    it('keeps Verify beside Apply and uses touch targets at narrow widths', async () => {
      const el = await mount('?mode=optimize', null, true);
      await waitUntil(() => shadow(el, 'article'));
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
      draft.value = 'Keep this draft';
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
      expect(shadow(el, '[data-testid=case-release]')).to.exist;
      shadow(el, '.return-analysis')!.click();
      await waitUntil(
        () => el.shadowRoot!.activeElement === shadow(el, '[data-inspect]')
      );
      expect(location.search).to.contain('turn=original');
      expect(shadow(el, 'talk-composer')).to.equal(composer);
      expect(draft.value).to.equal('Keep this draft');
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
});
