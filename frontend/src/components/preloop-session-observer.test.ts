import {
  currentUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../api';
import { Router } from '../router';
import { takeSessionSearch } from '../utils/session-search-context';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport, sendKeys } from '@web/test-runner-commands';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import { resetConfirmDialogForTests } from './confirm-dialog';
import './preloop-session-observer';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PreloopSessionObserver } from './preloop-session-observer';

describe('PreloopSessionObserver', () => {
  const originalUrl = window.location.href;
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;

  const session = {
    id: 'runtime-session-1',
    session_source_type: 'claude_code',
    session_source_id: 'workspace-42',
    session_reference: 'claude-session-42',
    runtime_principal_name: 'Claude Workspace',
    started_at: '2026-03-09T18:00:00Z',
    last_activity_at: '2026-03-09T20:00:00Z',
    ended_at: null,
    latest_model_alias: 'anthropic/claude-sonnet-4',
    latest_provider_name: 'Anthropic',
    is_active_now: true,
    activity_status: 'active_now',
    total_requests: 1,
    successful_requests: 1,
    failed_requests: 0,
    token_usage: {
      prompt_tokens: 1200,
      completion_tokens: 100,
      total_tokens: 1300,
    },
    estimated_cost: 0.42,
    last_request_at: '2026-03-09T20:00:00Z',
  };

  /** Pending approvals the stubbed list endpoint returns. */
  const PENDING_APPROVALS: Array<Record<string, unknown>> = [];

  it('does not follow an explicitly idle turn even with a recent ingest timestamp (#2426)', async () => {
    const element = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        .sessions=${[{ ...session, turn_state: 'idle' }]}
        .features=${{ liveFollow: true }}
      ></preloop-session-observer>`
    );
    await element.updateComplete;
    await waitUntil(() => Boolean((element as any).activeSession));
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).not.to.contain('Following live');
  });

  it('says why a session has no summary while summaries are off', async () => {
    fetchStub
      .withArgs(sinon.match('/runtime-sessions/settings/summaries'))
      .callsFake(
        async () =>
          new Response(
            JSON.stringify({
              enabled: false,
              off_since: '2026-01-02T05:10:00Z',
              off_reason: 'turned off in the account settings',
            })
          )
      );
    const mount = (summary: string | null) =>
      fixture<PreloopSessionObserver>(
        html`<preloop-session-observer
          .sessions=${[{ ...session, summary }]}
        ></preloop-session-observer>`
      );
    const line = (element: PreloopSessionObserver) =>
      element.shadowRoot!.querySelector('[data-testid="summaries-off"]');
    const without = await mount(null);
    await waitUntil(() => line(without));
    expect(line(without)!.textContent).to.contain(
      'turned off in the account settings'
    );
    const written = await mount('Reviewed the example change');
    await waitUntil(() => Boolean((written as any).activeSession));
    await written.updateComplete;
    expect(line(written)).to.equal(null);
    // Nothing to explain, so the setting was not read for it.
    expect(
      fetchStub.args.filter(([url]) =>
        String(url).includes('/settings/summaries')
      )
    ).to.have.length(1);
  });

  it('labels imported usage estimates in the detail header (#2425)', async () => {
    const element = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        .sessions=${[
          {
            ...session,
            total_requests: null,
            usage_source: 'imported',
            cost_is_known: true,
          },
        ]}
      ></preloop-session-observer>`
    );
    await element.updateComplete;
    await waitUntil(() => Boolean((element as any).activeSession));
    await element.updateComplete;
    expect(
      element.shadowRoot!.querySelector('.session-facts')!.textContent
    ).to.contain('Cost est.');
  });

  it('loads a page around a linked activity instead of walking old pages (#2423)', async () => {
    const element = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        .sessions=${[session]}
        .focusTurnId=${'old-turn'}
      ></preloop-session-observer>`
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/activity?'))
    );
    const url = String(
      fetchStub
        .getCalls()
        .find((call) => String(call.args[0]).includes('/activity?'))!.args[0]
    );
    expect(new URL(url, location.origin).searchParams.get('around')).to.equal(
      'old-turn'
    );
    expect(
      new URL(url, location.origin).searchParams.get('page_by_turn')
    ).to.equal('true');
  });

  it('loads the matched turn when changing sessions from agent search', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        layout="full"
        scope="managed_agent"
        scopeId="agent"
        .selectedSessionId=${session.id}
        .sessions=${[session, { ...session, id: 'other' }]}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!(el as any).loadedEvents[session.id]);
    const panel = el.shadowRoot!.querySelector('session-list-panel')!;
    panel.dispatchEvent(
      new CustomEvent('session-selected', {
        detail: { sessionId: 'other', turnId: 'specific-match' },
      })
    );
    await waitUntil(() => !!(el as any).loadedEvents.other);
    expect(el.focusTurnId).to.equal('specific-match');
    const requests = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/other/activity?'));
    expect(requests).to.have.length(1);
    expect(
      new URL(String(requests[0].args[0]), location.origin).searchParams.get(
        'around'
      )
    ).to.equal('specific-match');
  });

  it('reads a match once on the loaded session and allows a newer match to supersede it', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        layout="full"
        scope="managed_agent"
        scopeId="agent"
        .selectedSessionId=${session.id}
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    await waitUntil(
      () =>
        !!(el as any).loadedEvents[session.id] &&
        !!(el as any).loadedActivity[session.id] &&
        !(el as any).loadingSessionId
    );
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub
      .withArgs(sinon.match(/around=first-match/))
      .callsFake(async () => {
        await gate;
        return Response.json({ items: [] });
      });
    const select = (turnId: string) =>
      el.shadowRoot!.querySelector('session-list-panel')!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: session.id, turnId },
        })
      );
    const reads = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes('/activity?') && url.includes('around='))
        .map((url) => new URL(url, location.origin).searchParams.get('around'));
    try {
      select('first-match');
      await el.updateComplete;
      await waitUntil(() => reads().length > 0);
      expect(reads()).to.deep.equal(['first-match']);
      select('next-match');
      await el.updateComplete;
      await waitUntil(() => !(el as any).loadingSessionId);
      expect(reads()).to.deep.equal(['first-match', 'next-match']);
      expect(el.focusTurnId).to.equal('next-match');
    } finally {
      release();
    }
  });

  it('clears a previous turn focus before selecting a different session', async () => {
    const element = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session, { ...session, id: 'second-session' }]}
        .focusTurnId=${'old-turn'}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !(element as any).loadingSessionId);
    await (element as any).openFromList('second-session', null);
    const reads = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/second-session/'));
    expect(reads.length).to.be.greaterThan(0);
    expect(
      reads.every((call) => !String(call.args[0]).includes('around='))
    ).to.equal(true);
  });

  it('loads both sides of a focused activity window without losing cursors', async () => {
    const item = (id: string) => ({
      activity_id: id,
      activity_type: 'transcript_message',
      timestamp: '2026-03-09T20:00:00Z',
      title: id,
      metadata: { role: 'assistant', text: id },
    });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) => String(url).includes('/activity?'))
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), location.origin);
        const older = url.searchParams.has('before');
        const newer = url.searchParams.has('after');
        return new Response(
          JSON.stringify({
            items: [
              item(older ? 'older-row' : newer ? 'newer-row' : 'focused-row'),
            ],
            has_more: !older,
            next_before: older
              ? null
              : newer
                ? 'wrong-older-cursor'
                : 'older-cursor',
            has_newer: !newer,
            next_after: newer
              ? null
              : older
                ? 'wrong-newer-cursor'
                : 'newer-cursor',
          })
        );
      });
    const element = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        .sessions=${[session]}
        .focusTurnId=${'focused-row'}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() =>
      Boolean(element.shadowRoot!.querySelector('[data-load-newer-activity]'))
    );
    // The replay panel may already be paging older activity on its own; this
    // call is then a no-op, so wait for the older page to land and for no
    // load to be in flight. Clicking earlier is ignored by loadNewerActivity.
    await (element as any).loadMoreEvents(session.id);
    await waitUntil(
      () =>
        !(element as any).loadedActivityPages[session.id].hasMore &&
        !(element as any).loadingMoreEventsForSessionId
    );
    await element.updateComplete;
    expect((element as any).loadedActivityPages[session.id].nextAfter).to.equal(
      'newer-cursor'
    );
    (
      element.shadowRoot!.querySelector(
        '[data-load-newer-activity]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => !(element as any).loadedActivityPages[session.id].hasNewer
    );
    const newerCall = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('after='));
    expect(
      new URL(String(newerCall!.args[0]), location.origin).searchParams.get(
        'after'
      )
    ).to.equal('newer-cursor');
    expect((element as any).loadedActivityPages[session.id].hasMore).to.equal(
      false
    );
    expect(
      (element as any).loadedActivityPages[session.id].nextBefore
    ).to.equal(null);
    expect(
      (element as any).loadedActivity[session.id].map(
        (row: any) => row.activity_id
      )
    ).to.have.members(['focused-row', 'older-row', 'newer-row']);
    await element.updateComplete;
    expect(
      element.shadowRoot!.querySelector('[data-load-newer-activity]')
    ).to.equal(null);
  });

  it('drops a newer activity page if the selection changes while loading', async () => {
    const element = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        .sessions=${[session, { ...session, id: 'second-session' }]}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() => !(element as any).loadingSessionId);
    (element as any).loadedActivityPages[session.id] = {
      hasMore: false,
      nextBefore: null,
      hasNewer: true,
      nextAfter: 'newer-cursor',
    };
    let finish!: (response: Response) => void;
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).includes('after=newer-cursor')
        )
      )
      .returns(
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
      );
    const pending = (element as any).loadNewerActivity(session.id);
    await waitUntil(() => Boolean(finish));
    await (element as any).openFromList('second-session', null);
    finish(
      new Response(
        JSON.stringify({
          items: [{ activity_id: 'stale-row' }],
          has_newer: false,
        })
      )
    );
    await pending;
    expect(
      ((element as any).loadedActivity[session.id] ?? []).some(
        (row: any) => row.activity_id === 'stale-row'
      )
    ).to.equal(false);
  });

  beforeEach(async () => {
    await setViewport({ width: 1440, height: 1000 });
    invalidateUserProfileCache();
    PENDING_APPROVALS.length = 0;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .returns(() => undefined);
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/auth/users/me')) {
        return new Response(
          JSON.stringify({ id: 'member', permissions: null })
        );
      }
      if (url.includes('/gateway-events/') && url.includes('/summary')) {
        return new Response(
          JSON.stringify({
            event_id: 'event-1',
            title: 'Widget replay request',
            summary:
              'The user asked the agent to build a session replay widget.',
            key_points: ['User wants replay clarity', '1300 tokens'],
            risk_level: 'low',
            next_action: null,
            generated_by: 'model',
            model_name: 'fast-model',
            estimated_summary_cost: 0.001,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/ai-models')) {
        return new Response(
          JSON.stringify([
            {
              id: 'model-1',
              name: 'fast-model',
              provider_name: 'anthropic',
              model_kind: 'llm',
              model_identifier: 'claude-sonnet-4',
              is_default: true,
              created_at: '2026-03-09T00:00:00Z',
              updated_at: '2026-03-09T00:00:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/requests')) {
        const failedOnly = url.includes('failed_only=true');
        const items = [
          {
            id: 'req-ok',
            timestamp: '2026-03-09T20:00:00Z',
            model_alias: 'gpt-4o',
            provider_name: 'openai',
            status_code: 200,
            is_error: false,
            finish_reason: 'stop',
            is_retry: false,
            prompt_tokens: 500,
            completion_tokens: 500,
            total_tokens: 1000,
            estimated_cost: 0.02,
            endpoint: '/v1/chat/completions',
            tools: [],
            tools_total_schema_tokens: 0,
          },
          {
            id: 'req-fail',
            timestamp: '2026-03-09T20:05:00Z',
            model_alias: 'gpt-4o',
            provider_name: 'openai',
            status_code: 500,
            is_error: true,
            finish_reason: null,
            is_retry: false,
            prompt_tokens: 10,
            completion_tokens: 0,
            total_tokens: 10,
            estimated_cost: 0.0,
            endpoint: '/v1/chat/completions',
            tools: [],
            tools_total_schema_tokens: 0,
          },
        ];
        const filtered = failedOnly
          ? items.filter((item) => item.is_error)
          : items;
        return new Response(
          JSON.stringify({
            items: filtered,
            total: filtered.length,
            failed_count: 1,
            limit: 25,
            offset: 0,
            next_offset: null,
            has_more: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/gateway-events')) {
        return new Response(
          JSON.stringify({
            logs: [
              {
                id: 'event-1',
                timestamp: '2026-03-09T20:00:00Z',
                type: 'model_gateway_call',
                payload: {
                  outcome: 'success',
                  model_alias: 'anthropic/claude-sonnet-4',
                  prompt_tokens: 1200,
                  completion_tokens: 100,
                  total_tokens: 5000,
                  estimated_cost: 0.42,
                  conversation_preview: {
                    messages: [
                      {
                        role: 'user',
                        text: 'Build a widget that replays agent sessions',
                      },
                      {
                        role: 'assistant',
                        text: 'I will inspect the existing session views.',
                      },
                    ],
                  },
                },
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/activity')) {
        return new Response(
          JSON.stringify({
            items: [
              {
                activity_type: 'model_interaction',
                timestamp: '2026-03-09T20:00:00Z',
                title: 'Duplicate model summary',
                summary: 'POST /anthropic/v1/messages',
                status: 'success',
              },
              {
                activity_type: 'model_gateway_call',
                timestamp: '2026-03-09T20:00:00Z',
                title: 'Duplicate stored gateway call',
                status: 'success',
              },
              {
                activity_type: 'session_started',
                timestamp: '2026-03-09T18:00:00Z',
                title: 'Session started',
                summary: 'Claude Workspace',
                status: 'info',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/summaries')) {
        return new Response(
          JSON.stringify({
            title: 'Widget implementation session',
            description: 'Model summary from the fast-model endpoint.',
            risk_level: 'low',
            highlights: ['1 model request', '1300 total tokens'],
            next_action: null,
            generated_by: 'local',
            fast_model_name: 'fast-model',
            estimated_summary_cost: 0,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/optimizations')) {
        return new Response(
          JSON.stringify({
            generated_by: 'model',
            fast_model_name: 'fast-model',
            model_id: 'model-1',
            model_name: 'fast-model',
            token_usage: {
              prompt_tokens: 120,
              completion_tokens: 20,
              total_tokens: 140,
            },
            estimated_optimization_cost: 0.004,
            suggestions: [
              {
                id: 'trim-context',
                title: 'Trim prompt context',
                description: 'Most tokens were prompt-side.',
                expected_savings_tokens: 300,
                expected_savings_usd: 0.08,
                confidence: 'medium',
                action_label: 'Review context segments',
                evidence: ['1200 prompt tokens'],
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/approval-requests')) {
        return new Response(JSON.stringify(PENDING_APPROVALS), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    window.history.replaceState(null, '', originalUrl);
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
  });

  function deepText(el: Element | ShadowRoot | null | undefined): string {
    if (!el) return '';
    let text = el.textContent || '';
    el.querySelectorAll('*').forEach((child) => {
      const shadow = (child as HTMLElement).shadowRoot;
      if (shadow) text += ` ${deepText(shadow)}`;
    });
    return text;
  }

  it('offers retry without suggesting title matches when no sessions are loaded', async () => {
    fetchStub
      .withArgs('/api/v1/runtime-sessions/find', sinon.match.any)
      .resolves(new Response(null, { status: 500 }));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        scopeId="agent-1"
        .sessions=${[]}
      ></preloop-session-observer>`
    );
    const root = el.shadowRoot!;
    const input = root.querySelector(
      'sl-input[aria-label="Search sessions"]'
    ) as HTMLInputElement;
    input.value = 'catalog';
    input.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(() => !!root.querySelector('[data-testid="retry-find"]'));
    const status = root.querySelector('.sidebar [role="status"]')!.textContent;
    expect(status).to.contain('Search is unavailable');
    expect(status).not.to.contain('Showing title matches');
  });

  it('keeps loaded title matches and offers one retry when content search fails', async () => {
    const find = fetchStub.withArgs(
      '/api/v1/runtime-sessions/find',
      sinon.match.any
    );
    find.onFirstCall().resolves(new Response(null, { status: 500 }));
    find.onSecondCall().resolves(new Response(JSON.stringify({ items: [] })));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        scopeId="agent-1"
        .sessions=${[
          { ...session, title: 'Catalog review' },
          { ...session, id: 'other', title: 'Unrelated' },
        ]}
      ></preloop-session-observer>`
    );
    const root = el.shadowRoot!;
    const input = root.querySelector(
      'sl-input[aria-label="Search sessions"]'
    ) as HTMLInputElement;
    input.value = 'catalog';
    input.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(() => !!root.querySelector('[data-testid="retry-find"]'));
    const go = sinon.stub(Router, 'go').returns(true);
    try {
      root.querySelector<HTMLElement>('[data-search-all]')!.click();
      const path = String(go.firstCall.args[0]);
      expect(path).not.to.contain('catalog');
      const handle = new URL(path, location.origin).searchParams.get(
        'searchRef'
      );
      expect(takeSessionSearch(handle)).to.equal('catalog');
      expect(takeSessionSearch(handle)).to.be.undefined;
    } finally {
      go.restore();
    }
    const panel = root.querySelector('session-list-panel')!;
    expect(
      panel.shadowRoot!.querySelectorAll('.session-select')
    ).to.have.length(1);
    expect(panel.shadowRoot!.textContent).to.contain('Catalog review');
    expect(
      root
        .querySelector('.sidebar')!
        .textContent!.match(/Search is unavailable/g)
    ).to.have.length(1);
    (root.querySelector('[data-testid="retry-find"]') as HTMLElement).click();
    await waitUntil(
      () => !!panel.shadowRoot!.textContent?.includes('No sessions matched')
    );
    expect(find.callCount).to.equal(2);
  });

  it('rechecks a masked case pin after the case authorizes spend', async () => {
    const path = '/api/v1/runtime-sessions/' + session.id;
    fetchStub.withArgs(path).callsFake(async () => Response.json({ session }));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        caseMode="replay"
        .hideCost=${true}
        .sessions=${[]}
        .selectedSessionId=${session.id}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!el['activeSession']);
    expect(el['activeSession']!.raw.cost_withheld).to.equal(true);
    el.hideCost = false;
    await waitUntil(() => el['activeSession']?.raw.estimated_cost === 0.42);
    expect(fetchStub.withArgs(path).callCount).to.equal(2);
  });

  it('rechecks a masked case pin while its first read is still settling', async () => {
    const path = '/api/v1/runtime-sessions/' + session.id;
    fetchStub.withArgs(path).callsFake(async () => Response.json({ session }));
    const el = document.createElement(
      'preloop-session-observer'
    ) as PreloopSessionObserver;
    el.caseMode = 'replay';
    el.hideCost = true;
    el.sessions = [];
    el.selectedSessionId = session.id;
    const select = el['selectSession'].bind(el);
    const settling = Promise.withResolvers<void>();
    const selectStub = sinon.stub(
      el,
      'selectSession' as never
    ) as sinon.SinonStub;
    selectStub.callsFake(async (id: string) => {
      await select(id);
      await settling.promise;
    });
    await fixture(html`<div>${el}</div>`);
    await waitUntil(() => !!el['activeSession']);
    expect(el['pinnedSessionPending']).to.equal(session.id);

    el.hideCost = false;
    await waitUntil(() => el['activeSession']?.raw.estimated_cost === 0.42);
    expect(fetchStub.withArgs(path).callCount).to.equal(2);
    settling.resolve();
  });

  it('masks a retained pin, cached activity and later live charges on refusal', async () => {
    const older = { ...session, id: 'older-session', agent_id: 'agent-1' };
    fetchStub
      .withArgs('/api/v1/runtime-sessions/older-session')
      .resolves(new Response(JSON.stringify({ session: older })));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${older.id}
      ></preloop-session-observer>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        !!root.querySelector('.session-facts')?.textContent?.includes('$0.42')
    );
    const replay = root.querySelector('session-replay-panel')!;
    await waitUntil(() => !!replay.shadowRoot?.textContent?.includes('$0.42'));
    el.sessions = [
      {
        ...session,
        estimated_cost: null,
        cost_withheld: true,
        cost_is_known: false,
      },
    ];
    await el.updateComplete;
    const gateway = subscribeStub
      .getCalls()
      .find((call) => call.args[0] === 'gateway_activity')!;
    gateway.args[1]({
      id: 'late',
      type: 'model_gateway_call',
      payload: {
        runtime_session_id: older.id,
        managed_agent_id: 'agent-1',
        estimated_cost: 9.87,
        model_alias: 'Small model',
        total_tokens: 321,
        outcome: 'success',
        conversation_preview: {
          messages: [{ role: 'user', text: 'Keep this text' }],
        },
      },
    });
    await el.updateComplete;
    expect(root.querySelector('.session-facts')!.textContent).to.contain(
      'Withheld'
    );
    expect(root.querySelector('.session-facts')!.textContent).to.contain(
      '1.3K'
    );
    expect(replay.shadowRoot!.textContent).not.to.match(/\$[0-9]/);
    expect(replay.shadowRoot!.textContent).to.contain('Keep this text');
    expect(
      root.querySelector('session-list-panel')!.shadowRoot!.textContent
    ).not.to.contain('$0.42');
  });

  it('honors an agent header refusal without replacing the session page', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    const facts = (): string =>
      el.shadowRoot!.querySelector('.session-facts')?.textContent ?? '';
    await waitUntil(() => facts().includes('$0.42'));
    el.talkAgent = { id: 'agent-1', cost_withheld: true } as NonNullable<
      typeof el.talkAgent
    >;
    await el.updateComplete;
    expect(facts()).to.include('Withheld');
    expect(facts()).to.include('1.3K');
    expect(facts()).not.to.include('$');
    el.talkAgent = null;
    el.hideCost = true;
    await el.updateComplete;
    expect(facts()).not.to.include('$');
  });

  it('rechecks expired access on activity and recovers without polling', async () => {
    const clock = sinon.useFakeTimers({ now: Date.now(), toFake: ['Date'] });
    const team = {
      id: 'member',
      account_id: 'account',
      permissions: ['view_cost', 'view_runtime_sessions'],
    };
    const profile = fetchStub.withArgs('/api/v1/auth/users/me');
    profile.callsFake(async () => Response.json(team));
    try {
      const el = await fixture<PreloopSessionObserver>(
        html`<preloop-session-observer
          .sessions=${[session]}
        ></preloop-session-observer>`
      );
      const facts = (): string =>
        el.shadowRoot!.querySelector('.session-facts')?.textContent ?? '';
      await waitUntil(() => facts().includes('$0.42'));
      let finish!: (response: Response) => void;
      profile
        .onSecondCall()
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      clock.tick(46000);
      expect(profile.callCount).to.equal(1);
      el.requestUpdate();
      await el.updateComplete;
      expect(facts()).to.include('Withheld');
      el.sessions = [{ ...session, estimated_cost: 12.34 }];
      await el.updateComplete;
      expect(facts()).not.to.include('$');
      expect(profile.callCount).to.equal(2);
      finish(Response.json(team));
      await waitUntil(() => facts().includes('$12.34'));
      clock.tick(46000);
      profile.onThirdCall().resolves(new Response(null, { status: 503 }));
      el.requestUpdate();
      await el.updateComplete;
      await waitUntil(() => profile.callCount === 3);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(facts()).not.to.include('$');
      el.requestUpdate();
      await el.updateComplete;
      expect(profile.callCount).to.equal(3);
      clock.tick(46000);
      expect(profile.callCount).to.equal(3);
      el.sessions = [{ ...session, estimated_cost: 0 }];
      await waitUntil(() => facts().includes('$0.00'));
      expect(profile.callCount).to.equal(4);
      el.sessions = [{ ...session, cost_withheld: true }];
      await el.updateComplete;
      expect(facts()).to.include('Withheld');
    } finally {
      clock.restore();
    }
  });

  it('does not trust an unavailable profile even with a priced row', async () => {
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .resolves(new Response('{}', { status: 403 }));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.session-facts'));
    const facts = el.shadowRoot!.querySelector('.session-facts')!.textContent;
    expect(facts).to.include('Withheld');
    expect(facts).not.to.include('$');
  });

  it('uses the verified profile without a choice and never transfers money across identities', async () => {
    const member = { id: 'member', account_id: 'account' };
    const granted = {
      ...member,
      permissions: ['view_runtime_sessions', 'view_cost'],
    };
    let profile: Record<string, unknown> = {
      ...member,
      permissions: ['view_runtime_sessions'],
    };
    const reads = fetchStub.withArgs('/api/v1/auth/users/me');
    reads.callsFake(async () => Response.json(profile));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    const facts = (): string =>
      el.shadowRoot!.querySelector('.session-facts')?.textContent ?? '';
    // The header can already say Withheld while verification is pending.
    const expectWithheld = async (): Promise<void> => {
      await waitUntil(() => !!currentUserProfile());
      await el.updateComplete;
      expect(currentUserProfile()).to.deep.equal(profile);
      expect(facts()).to.include('Withheld');
      expect(facts()).not.to.contain('$');
    };
    await expectWithheld();
    profile = member;
    invalidateApiCaches('refresh');
    await expectWithheld();
    profile = granted;
    invalidateApiCaches('refresh');
    await waitUntil(() => facts().includes('$0.42'));
    for (profile of [
      { ...granted, account_id: 'other-account' },
      { ...granted, id: 'other' },
      { ...member, id: 'other', permissions: null },
    ]) {
      invalidateApiCaches();
      await expectWithheld();
    }
    expect(reads.callCount).to.equal(6);
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/console/me'))
    ).to.be.false;
  });

  it('resolves a pinned session beyond the first page without selecting the newest', async () => {
    const older = { ...session, id: 'older-session', agent_id: 'agent-1' };
    fetchStub
      .withArgs('/api/v1/runtime-sessions/older-session')
      .resolves(new Response(JSON.stringify({ session: older })));
    const selected: string[] = [];
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'older-session'}
        @session-selected=${(event: CustomEvent) => selected.push(event.detail.sessionId)}
      ></preloop-session-observer>`
    );
    await waitUntil(() => (el as any).activeSessionId === 'older-session');
    expect(selected).to.deep.equal(['older-session']);
    expect((el as any).observedSessions.map((row: any) => row.id)).to.include(
      'older-session'
    );
    el.sessions = [{ ...session }];
    await el.updateComplete;
    expect((el as any).activeSessionId).to.equal('older-session');
  });

  for (const failure of ['missing', 'other-agent', 'invalid', 'empty']) {
    it(`does not substitute another session when the pinned session is ${failure}`, async () => {
      const id =
        failure === 'invalid'
          ? '../other'
          : failure === 'empty'
            ? ''
            : 'unavailable-session';
      fetchStub
        .withArgs('/api/v1/runtime-sessions/unavailable-session')
        .resolves(
          failure === 'missing'
            ? new Response('{}', { status: 404 })
            : new Response(
                JSON.stringify({
                  session: { ...session, id, agent_id: 'another-agent' },
                })
              )
        );
      const selected: string[] = [];
      const el = await fixture<PreloopSessionObserver>(
        html`<preloop-session-observer
          scope="managed_agent"
          .scopeId=${'agent-1'}
          .sessions=${[session]}
          .selectedSessionId=${id}
          @session-selected=${(event: CustomEvent) => selected.push(event.detail.sessionId)}
        ></preloop-session-observer>`
      );
      await waitUntil(() => !!el.shadowRoot?.querySelector('[role="alert"]'));
      expect((el as any).activeSessionId).to.equal(null);
      expect(selected).to.deep.equal([]);
      expect(
        el.shadowRoot?.querySelector('[role="alert"]')?.textContent
      ).to.contain('Select another session');
      await (el as any).selectSession(session.id, { userInitiated: true });
      expect((el as any).activeSessionId).to.equal(session.id);
      expect((el as any).pinnedSessionError).to.equal(null);
    });
  }

  it('clears an unavailable pin and resumes auto-selection when the host removes it', async () => {
    fetchStub
      .withArgs('/api/v1/runtime-sessions/missing-session')
      .callsFake(async () => new Response('{}', { status: 404 }));
    const el = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'missing-session'}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('[role="alert"]'));
    el.selectedSessionId = null;
    await waitUntil(() => (el as any).activeSessionId === session.id);
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('[role="alert"]')).to.equal(null);
    expect((el as any).pinnedSessionPending).to.equal(null);
  });

  it('does not retry an unavailable pin on refresh until the requested id changes', async () => {
    const missing = fetchStub.withArgs(
      '/api/v1/runtime-sessions/missing-session'
    );
    missing.callsFake(async () => new Response('{}', { status: 404 }));
    const el = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'missing-session'}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('[role="alert"]'));
    const calls = missing.callCount;
    for (let i = 0; i < 3; i++) {
      el.sessions = [{ ...session }];
      await el.updateComplete;
      await el.reload();
    }
    expect(missing.callCount).to.equal(calls);
    expect(el.shadowRoot?.querySelector('[role="alert"]')).to.exist;
    el.selectedSessionId = null;
    await waitUntil(() => (el as any).activeSessionId === session.id);
    el.selectedSessionId = 'missing-session';
    await waitUntil(() => missing.callCount > calls);
    await waitUntil(() => !!el.shadowRoot?.querySelector('[role="alert"]'));
    expect(missing.callCount).to.equal(calls + 1);
  });

  it('does not let queued auto-selection replace a newly empty pin', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'../invalid'}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('[role="alert"]'));
    const frames: FrameRequestCallback[] = [];
    const frame = sinon
      .stub(window, 'requestAnimationFrame')
      .callsFake((callback) => {
        frames.push(callback);
        return frames.length;
      });
    try {
      el.selectedSessionId = null;
      await el.updateComplete;
      expect(frames.length).to.be.greaterThan(0);
      el.selectedSessionId = '';
      await el.updateComplete;
    } finally {
      frame.restore();
    }
    for (const callback of frames) callback(performance.now());
    await el.updateComplete;
    expect((el as any).activeSessionId).to.equal(null);
    expect(el.shadowRoot?.querySelector('[role="alert"]')).to.exist;
  });

  it('invalidates an in-flight pinned read when the host removes the pin', async () => {
    let release!: (response: Response) => void;
    fetchStub.withArgs('/api/v1/runtime-sessions/older-session').returns(
      new Promise<Response>((resolve) => {
        release = resolve;
      })
    );
    const el = await fixture<PreloopSessionObserver>(
      html` <preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'older-session'}
      >
      </preloop-session-observer>`
    );
    await waitUntil(() => !!release);
    el.selectedSessionId = null;
    await waitUntil(() => (el as any).activeSessionId === session.id);
    expect((el as any).pinnedSessionPending).to.equal(null);
    release(
      new Response(
        JSON.stringify({
          session: { ...session, id: 'older-session', agent_id: 'agent-1' },
        })
      )
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect((el as any).activeSessionId).to.equal(session.id);
    expect(
      (el as any).observedSessions.map((row: any) => row.id)
    ).not.to.include('older-session');
  });

  it('ignores an older pinned read after the user chooses another session', async () => {
    let release!: (response: Response) => void;
    fetchStub.withArgs('/api/v1/runtime-sessions/older-session').returns(
      new Promise<Response>((resolve) => {
        release = resolve;
      })
    );
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[session]}
        .selectedSessionId=${'older-session'}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!release);
    await (el as any).selectSession(session.id, { userInitiated: true });
    release(
      new Response(
        JSON.stringify({
          session: { ...session, id: 'older-session', agent_id: 'agent-1' },
        })
      )
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect((el as any).activeSessionId).to.equal(session.id);
  });

  it('loads optimization model choices only after opening optimization', async () => {
    const modelCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString().includes('/ai-models'));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
        .features=${{ optimization: true }}
      ></preloop-session-observer>`
    );
    await waitUntil(
      () => !!(el as any).activeSessionId && !(el as any).loadingSessionId
    );
    expect(modelCalls()).to.have.length(0);
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub
      .withArgs(
        sinon.match((input: RequestInfo | URL) =>
          input.toString().includes('/ai-models')
        )
      )
      .callsFake(async () => {
        await held;
        return new Response('[]', {
          headers: { 'Content-Type': 'application/json' },
        });
      });
    try {
      (el as any).setReplayMode('optimize');
      await waitUntil(() => (el as any).aiModelsLoading);
      await el.updateComplete;
      expect(deepText(el.shadowRoot)).to.include('Loading optimization models');
      (el as any).setReplayMode('replay');
      (el as any).setReplayMode('optimize');
      expect(modelCalls()).to.have.length(1);
    } finally {
      release();
    }
    await waitUntil(() => !(el as any).aiModelsLoading);
    expect(modelCalls()).to.have.length(1);
    (el as any).setReplayMode('replay');
    (el as any).setReplayMode('optimize');
    await el.updateComplete;
    expect(modelCalls()).to.have.length(1);
  });

  it('keeps both panes visible for full-layout callers without phone routing', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const el = await fixture<PreloopSessionObserver>(html`
        <preloop-session-observer
          layout="full"
          scope="managed_agent"
          .scopeId=${'example-agent'}
          .sessions=${[session]}
          .selectedSessionId=${session.id}
        ></preloop-session-observer>
      `);
      await waitUntil(() =>
        Boolean(el.shadowRoot!.querySelector('#session-title'))
      );
      expect(
        getComputedStyle(el.shadowRoot!.querySelector<HTMLElement>('.sidebar')!)
          .display
      ).to.not.equal('none');
      expect(
        getComputedStyle(el.shadowRoot!.querySelector<HTMLElement>('.content')!)
          .display
      ).to.not.equal('none');
      expect(el.shadowRoot!.querySelector('.back-to-list')).to.equal(null);
      expect(el.shadowRoot!.querySelector('.skip-detail')).to.exist;
    } finally {
      await setViewport({ width: 1280, height: 800 });
    }
  });

  it('renders normalized sessions and keeps optimizations opt-in', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );
    const text = deepText(el.shadowRoot);
    expect(text).to.include('Claude Workspace');
    // The unified chat renders the conversation as turns (supporting activity is
    // now inline rather than in a separate "Supporting activity" section).
    expect(text).to.include('Build a widget');
    expect(text).to.not.include('Duplicate model summary');
    expect(text).to.include('Requests');
    expect(text).to.include('Replay');
    expect(
      fetchStub.calledWithMatch(
        '/api/v1/runtime-sessions/runtime-session-1/optimizations'
      )
    ).to.be.false;
  });

  it('reads the event page with history=delta (#1586)', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      { timeout: 3000 }
    );
    const pageCalls = fetchStub
      .getCalls()
      .map((call) => call.args[0].toString())
      .filter((url) => /\/gateway-events\?/.test(url));
    expect(pageCalls.length).to.be.greaterThan(0);
    for (const url of pageCalls) expect(url).to.contain('history=delta');
  });

  it('reads the last 20 turns with a bounded history window (#1689)', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      { timeout: 3000 }
    );
    const pageCalls = fetchStub
      .getCalls()
      .map((call) => call.args[0].toString())
      .filter((url) => /\/gateway-events\?/.test(url) && /offset=/.test(url));
    expect(pageCalls.length).to.be.greaterThan(0);
    for (const url of pageCalls) {
      expect(url).to.contain('limit=20');
      expect(url).to.match(/history_window=\d+/);
    }
  });

  it('bounds the full layout to the window so the page does not grow (#1585)', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        layout="full"
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;
    const panel = el.shadowRoot!.querySelector('.observer') as HTMLElement;
    const height = () => panel.getBoundingClientRect().height;
    expect(height()).to.be.closeTo(Math.max(560, window.innerHeight - 120), 1);
    // A page with a message box under the panel leaves it less room.
    el.style.setProperty('--session-room', '300px');
    expect(height()).to.be.closeTo(300, 1);

    const embedded = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await embedded.updateComplete;
    expect(
      embedded.shadowRoot!.querySelector('.observer')!.getAttribute('style')
    ).to.contain('min-height: 520px');
  });

  it('uses only semantic chip colors for every header state', async () => {
    const el = await fixture<PreloopSessionObserver>(html`
      <preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>
    `);
    await waitUntil(() =>
      Boolean(el.shadowRoot!.querySelector('.session-heading .chip'))
    );
    for (const [state, label, variant] of [
      ['working', 'Working', 'success'],
      ['waiting_for_approval', 'Needs approval', 'warning'],
      ['your_turn', 'Your turn', 'neutral'],
      ['idle', 'Idle', 'neutral'],
      ['ended', 'Ended', 'neutral'],
      ['unknown', 'Idle', 'neutral'],
    ]) {
      el.sessions = [
        {
          ...session,
          turn_state: state,
          last_activity_at: new Date().toISOString(),
        },
      ];
      await el.updateComplete;
      const chip = el.shadowRoot!.querySelector('.session-heading .chip')!;
      expect(chip.textContent?.trim()).to.equal(label);
      expect(chip.getAttribute('variant')).to.equal(variant);
      expect(chip.hasAttribute('pill')).to.be.true;
    }
  });

  it('offers bounded keyboard resizing and keeps analysis separate', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        layout="full"
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    const root = el.shadowRoot!;
    const bar = root.querySelector<HTMLElement>('[role="separator"]')!;
    for (const [key, value] of [
      ['ArrowRight', '370'],
      ['Home', '340'],
      ['ArrowLeft', '340'],
      ['End', '440'],
      ['ArrowRight', '440'],
    ]) {
      bar.dispatchEvent(new KeyboardEvent('keydown', { key }));
      await el.updateComplete;
      expect(bar.getAttribute('aria-valuenow')).to.equal(value);
    }
    const grid = bar.parentElement!;
    expect(grid.style.getPropertyValue('--list-width').trim()).to.equal(
      '440px'
    );
    const capture = sinon.stub(bar, 'setPointerCapture');
    sinon.stub(bar, 'hasPointerCapture').returns(true);
    bar.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 7 }));
    expect(capture.calledOnceWith(7)).to.be.true;
    for (const [x, width] of [
      [100, 340],
      [385, 385],
      [600, 440],
    ]) {
      const clientX =
        grid.getBoundingClientRect().left + bar.offsetWidth / 2 + x;
      bar.dispatchEvent(
        new PointerEvent('pointermove', { pointerId: 7, clientX })
      );
      await el.updateComplete;
      expect(grid.style.getPropertyValue('--list-width').trim()).to.equal(
        width + 'px'
      );
    }
    bar.dispatchEvent(new PointerEvent('pointerup', { pointerId: 7 }));
    const modes = root.querySelectorAll<HTMLButtonElement>(
      '.session-modes button'
    );
    expect(modes[1].getAttribute('aria-pressed')).to.equal('true');
    modes[0].click();
    await el.updateComplete;
    expect(modes[0].getAttribute('aria-pressed')).to.equal('true');
    expect(modes[1].getAttribute('aria-pressed')).to.equal('false');
    expect(root.querySelector('[data-session-family]')).not.to.exist;
    expect(root.querySelector('.analysis-tools')!.textContent).to.contain(
      'Replay'
    );
    expect(root.querySelector('.analysis-tools')!.textContent).not.to.contain(
      'Conversation'
    );
  });

  it('shows parent, siblings and children as direct related-session links', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[
          { ...session, id: 'parent', title: 'Parent task' },
          {
            ...session,
            id: 'selected',
            title: 'Selected task',
            parent_session_id: 'parent',
          },
          {
            ...session,
            id: 'sibling',
            title: 'Sibling task',
            parent_session_id: 'parent',
          },
          {
            ...session,
            id: 'child',
            title: 'Child task',
            parent_session_id: 'selected',
          },
        ]}
        .selectedSessionId=${'selected'}
      ></preloop-session-observer>`
    );
    await waitUntil(() =>
      Boolean(el.shadowRoot!.querySelector('[data-session-family]'))
    );
    const nav = el.shadowRoot!.querySelector('[data-session-family]')!;
    expect(
      el.shadowRoot!.querySelectorAll('a[href$="sessionId=parent"]')
    ).to.have.length(1);
    expect(nav.querySelector('summary')!.textContent).to.contain(
      'Parent: Parent task'
    );
    expect(nav.textContent).to.contain('Parent:');
    expect(nav.textContent).to.contain('Sibling:');
    expect(nav.textContent).to.contain('Subagent:');
    expect(
      Array.from(nav.querySelectorAll('a')).map((link) =>
        link.getAttribute('href')
      )
    ).to.have.members([
      '/console/runtime-sessions?sessionId=parent',
      '/console/runtime-sessions?sessionId=sibling',
      '/console/runtime-sessions?sessionId=child',
    ]);
  });

  it('shows subagent lineage and finished turns, including an off-page parent', async () => {
    const child = {
      ...session,
      parent_session_id: 'parent-example',
      subagent_role: 'reviewer',
      turn_state: 'your_turn',
      turn_ended_at: '2026-03-09T20:00:00Z',
    };
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[child]}
      ></preloop-session-observer>`
    );
    await waitUntil(() =>
      Boolean(el.shadowRoot!.querySelector('[data-parent-session]'))
    );
    expect(
      el.shadowRoot!.querySelector('[data-session-lineage]')!.textContent
    ).to.contain('Subagent · reviewer');
    expect(
      el
        .shadowRoot!.querySelector('[data-parent-session]')!
        .getAttribute('href')
    ).to.contain('sessionId=parent-example');
    expect(
      el.shadowRoot!.querySelector('.session-heading .chip')!.textContent
    ).to.contain('Turn finished');
    el.sessions = [
      {
        ...child,
        turn_state: 'working',
        turn_ended_at: null,
        last_activity_at: new Date().toISOString(),
      },
    ];
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('.session-heading .chip')!.textContent
    ).to.contain('Working');
  });

  it('uses compact header tokens with the exact count available on hover', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.session-facts dd'));
    const tokens = el.shadowRoot!.querySelector('.session-facts dd')!;
    expect(tokens.textContent?.trim()).to.equal('1.3K');
    expect(tokens.getAttribute('title')).to.equal('1,300');
  });

  it('scrolls a long session list inside the bounded panel', async () => {
    const many = Array.from({ length: 60 }, (_, index) => ({
      ...session,
      id: `session-${index}`,
      title: `Session ${index}`,
    }));
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        layout="full"
        .sessions=${many}
      ></preloop-session-observer>`
    );
    await el.updateComplete;
    const panel = el.shadowRoot!.querySelector<HTMLElement>('.observer')!;
    const sidebar = panel.querySelector<HTMLElement>('.sidebar')!;
    expect(panel.classList.contains('with-sidebar')).to.equal(true);
    const filler = document.createElement('div');
    filler.style.cssText = 'height: 5000px; min-height: 5000px';
    sidebar.appendChild(filler);

    // The panel is window high, so the list overflows it and must scroll on
    // its own: the page cannot reach the rows clipped below the panel.
    expect(sidebar.scrollHeight).to.be.greaterThan(sidebar.clientHeight);
    expect(getComputedStyle(sidebar).overflowY).to.equal('auto');
    sidebar.scrollTop = 1000;
    expect(sidebar.scrollTop).to.be.greaterThan(0);
  });

  it('keeps errors readable above a long transcript in the bounded panel', async () => {
    await loadShoelaceTokens();
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        layout="full"
        .sessions=${[session]}
      ></preloop-session-observer>`
    );
    await waitUntil(
      () => !!(el as any).activeSessionId && !(el as any).loadingSessionId
    );
    (el as any).error =
      'Session refresh failed. Retry to load recent activity.';
    await el.updateComplete;
    const content = el.shadowRoot!.querySelector<HTMLElement>('.content')!;
    const filler = document.createElement('div');
    filler.style.cssText = 'height: 5000px; min-height: 5000px';
    content.appendChild(filler);
    const alert = content.querySelector<HTMLElement>('sl-alert')!;
    await (alert as any).updateComplete;
    await waitUntil(
      () => alert.getBoundingClientRect().height > 40,
      'alert collapsed above the transcript'
    );
    expect(content.scrollHeight).to.be.greaterThan(content.clientHeight);
  });

  it('switches replay layout to chat transcript', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );
    const replayButton = Array.from(
      el.shadowRoot?.querySelectorAll<HTMLElement>(
        'sl-button, .session-modes button'
      ) || []
    ).find((button) => button.textContent?.trim() === 'Replay');
    expect(replayButton).to.exist;
    replayButton!.click();
    await el.updateComplete;

    expect(deepText(el.shadowRoot)).to.include(
      'I will inspect the existing session views.'
    );
  });

  it('shows replay view with time controls when replay mode is selected', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
        .features=${{ optimization: true }}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(() => deepText(el.shadowRoot).includes('Replay'), '', {
      timeout: 3000,
    });
    const replayButton = Array.from(
      el.shadowRoot?.querySelectorAll<HTMLElement>(
        'sl-button, .session-modes button'
      ) || []
    ).find((button) => button.textContent?.trim() === 'Replay');
    expect(replayButton).to.exist;
    replayButton!.click();
    await el.updateComplete;

    const replayPanel = el.shadowRoot?.querySelector('session-replay-panel');
    await replayPanel?.updateComplete;

    await waitUntil(
      () => deepText(replayPanel?.shadowRoot).includes('Start'),
      'Replay view did not load controls',
      { timeout: 3000 }
    );

    const replayText = deepText(replayPanel?.shadowRoot);
    expect(
      replayPanel?.shadowRoot?.querySelector('sl-button[title="Jump to start"]')
    ).to.exist;
    expect(
      replayPanel?.shadowRoot?.querySelector(
        'sl-button[title="Previous event"]'
      )
    ).to.exist;
    expect(
      replayPanel?.shadowRoot?.querySelector('sl-button[title="Next event"]')
    ).to.exist;
    expect(
      replayPanel?.shadowRoot?.querySelector('sl-button[title="Jump to end"]')
    ).to.exist;
    expect(replayPanel?.shadowRoot?.querySelector('select.speed-select-native'))
      .to.exist;
    expect(replayText).to.include('Tool call');
    expect(replayText).to.not.include('Loaded');
    expect(replayText).to.not.include('Comic');
    expect(replayText).to.include('1x');
  });

  it('summarizes long visible interactions when enabled', async () => {
    localStorage.setItem(
      'preloop.sessionObserver.summarizeCostAcknowledged',
      'true'
    );
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );
    // Programmatically enable summarizeVisibleContent as the toolbar button is removed
    (el as any).summarizeVisibleContent = true;
    await el.updateComplete;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('The user asked the agent'),
      '',
      { timeout: 3000 }
    );
    expect(
      fetchStub.calledWithMatch(
        '/api/v1/runtime-sessions/runtime-session-1/gateway-events/event-1/summary'
      )
    ).to.be.true;
  });

  it('loads the unified request timeline from /requests when Requests is clicked', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );

    const requestsButton = Array.from(
      el.shadowRoot?.querySelectorAll<HTMLElement>(
        'sl-button, .session-modes button'
      ) || []
    ).find((button) => button.textContent?.trim().startsWith('Usage log'));
    expect(requestsButton).to.exist;
    requestsButton!.click();

    await waitUntil(
      () =>
        Boolean(el.shadowRoot?.querySelector('session-request-timeline')) &&
        fetchStub.calledWithMatch(
          '/api/v1/runtime-sessions/runtime-session-1/requests'
        ),
      'request timeline did not load',
      { timeout: 3000 }
    );

    const timeline = el.shadowRoot?.querySelector('session-request-timeline');
    expect(timeline).to.exist;
  });

  it('keeps follow and the Requests return control out of Replay', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
        .features=${{ liveFollow: false }}
        .caseMode=${'replay'}
      ></preloop-session-observer>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('.toolbar'));
    const toolbar = el.shadowRoot!.querySelector('.toolbar')!;
    expect(toolbar.textContent).not.to.contain('Following live');
    expect(toolbar.textContent).not.to.contain('Pause follow');
    const visible = [...toolbar.querySelectorAll('sl-button')].filter(
      (button) => button.getClientRects().length
    );
    expect(
      visible.some((button) => button.textContent?.includes('Back to Live'))
    ).to.be.false;
  });

  it('opens the request timeline on the first Live case gesture', async () => {
    const el = await fixture<PreloopSessionObserver>(
      html`<preloop-session-observer
        .sessions=${[session]}
        .caseMode=${'live'}
      ></preloop-session-observer>`
    );
    await waitUntil(
      () => !!el.shadowRoot?.querySelector('session-request-timeline')
    );
    expect(
      fetchStub.calledWithMatch(
        '/api/v1/runtime-sessions/runtime-session-1/requests'
      )
    ).to.equal(true);
    const back = Array.from(el.shadowRoot!.querySelectorAll('sl-button')).find(
      (el) => el.textContent?.includes('Back to Live')
    )!;
    const returned = sinon.spy();
    el.addEventListener('case-live', returned);
    back.click();
    expect(returned.calledOnce).to.equal(true);
  });

  it('opens the budget creation dialog from a set_budget action', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );

    el.dispatchEvent(
      new CustomEvent('session-create-budget', {
        detail: {
          action: { type: 'set_budget', params: {} },
          suggestion: { id: 'budget' },
        },
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;

    const dialog = el.shadowRoot?.querySelector('sl-dialog');
    expect(dialog).to.exist;
    expect(deepText(el.shadowRoot)).to.include('Create budget for this agent');
  });

  it('switches to a failed-only request view from an open_events action', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;

    await waitUntil(
      () => deepText(el.shadowRoot).includes('Build a widget'),
      '',
      {
        timeout: 3000,
      }
    );

    el.dispatchEvent(
      new CustomEvent('session-inspect-requests', {
        detail: { failedOnly: true, eventIds: [] },
        bubbles: true,
        composed: true,
      })
    );

    await waitUntil(
      () =>
        fetchStub.calledWithMatch(
          '/api/v1/runtime-sessions/runtime-session-1/requests'
        ),
      'failed requests were not loaded',
      { timeout: 3000 }
    );

    const failedCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          typeof call.args[0] === 'string' &&
          call.args[0].includes('/requests') &&
          call.args[0].includes('failed_only=true')
      );
    expect(failedCall, 'expected a failed_only request call').to.exist;
  });

  it('renders a bounded empty state (no spinner) when there are no sessions', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;

    const panel = el.shadowRoot?.querySelector('session-replay-panel');
    expect(panel, 'replay panel renders').to.exist;
    await (panel as any).updateComplete;

    // The replay panel must not spin forever with nothing to load.
    expect((panel as any).loading, 'panel loading flag').to.equal(false);
    expect(panel!.shadowRoot?.querySelector('.loading sl-spinner')).to.not
      .exist;
    expect(deepText(el.shadowRoot)).to.include(
      'Select a session to follow it live or replay it.'
    );
    expect(deepText(el.shadowRoot)).to.not.include('Loading session replay');
  });

  it('explains the first gateway call on an agent scope with no sessions', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;

    const panel = el.shadowRoot?.querySelector('session-replay-panel');
    expect(panel).to.exist;
    await (panel as any).updateComplete;

    expect(deepText(el.shadowRoot)).to.include(
      'The first gateway call from this agent will appear here.'
    );
    expect(panel!.shadowRoot?.querySelector('.loading sl-spinner')).to.not
      .exist;
  });

  it('replaces the dead toolbar with a slim waiting pill when there are no sessions', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;

    const toolbar = el.shadowRoot?.querySelector('.toolbar');
    expect(toolbar).to.exist;
    expect(toolbar?.classList.contains('toolbar-waiting')).to.equal(true);
    expect(toolbar?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      'Live \u00b7 waiting for first session'
    );
    // None of the follow/replay/refresh controls are offered yet.
    expect(toolbar?.querySelector('sl-button')).to.not.exist;
  });

  it('reveals the full toolbar once the first session arrives', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        scope="managed_agent"
        .scopeId=${'agent-1'}
        .sessions=${[]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('.toolbar-waiting')).to.exist;

    el.sessions = [session];
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('.toolbar-waiting')).to.not.exist;
    expect(el.shadowRoot?.querySelector('.toolbar sl-button')).to.exist;
  });

  it('links the toolbar to the evidence export pre-filtered to the session', async () => {
    const id = '7d3c1e2a-4b5f-4c6d-8e9f-0a1b2c3d4e5f';
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[{ ...session, id }]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await waitUntil(
      () =>
        el.shadowRoot?.querySelector('[data-testid="add-to-evidence-export"]'),
      'export entry point did not render'
    );
    const button = el.shadowRoot!.querySelector(
      '[data-testid="add-to-evidence-export"]'
    ) as HTMLElement;
    expect(button.textContent).to.contain('Add to evidence export');
    // In the overflow menu with Refresh, not a toolbar button (#1689).
    expect(button.closest('sl-dropdown.more-actions')).to.exist;
    const url = new URL(button.getAttribute('data-href')!, 'http://x');
    expect(url.pathname).to.equal('/console/settings/records');
    expect(url.hash).to.equal('#period-exports');
    expect(url.searchParams.get('runtime_session_id')).to.equal(id);
    expect(url.searchParams.get('start')).to.equal('2026-03-09');
    expect(url.searchParams.get('end')).to.equal('2026-03-10');
  });

  it('offers no evidence export for a row that is not a runtime session', async () => {
    const el = (await fixture(
      html`<preloop-session-observer
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('.toolbar sl-button')).to.exist;
    expect(
      el.shadowRoot?.querySelector('[data-testid="add-to-evidence-export"]')
    ).to.not.exist;
  });

  describe('Collapsing session list', () => {
    const secondSession = {
      ...session,
      id: 'runtime-session-2',
      session_reference: 'claude-session-43',
      runtime_principal_name: 'Second Workspace',
    };

    it('keeps the full list visible after auto-selection on load', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, secondSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      // Auto-selection is not operator intent: the browsable list must stay.
      expect(el.shadowRoot?.querySelector('session-list-panel')).to.exist;
      expect(el.shadowRoot?.querySelector('.session-picker-bar')).to.not.exist;
    });

    it('collapses the list into a picker bar when the operator selects a session', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, secondSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      const listPanel = el.shadowRoot?.querySelector('session-list-panel');
      expect(listPanel).to.exist;
      listPanel!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: 'runtime-session-2' },
          bubbles: true,
          composed: true,
        })
      );
      // The collapse animates: the column shrinks shut first, then the DOM
      // swaps to the picker bar. Wait for the swap rather than asserting
      // synchronously.
      await waitUntil(
        () => el.shadowRoot?.querySelector('.session-picker-bar'),
        'picker bar did not appear after collapse animation',
        { timeout: 3000 }
      );
      expect(el.shadowRoot?.querySelector('session-list-panel')).to.not.exist;
      const picker = el.shadowRoot?.querySelector('.session-picker-bar');
      expect(picker, 'picker bar present').to.exist;
      const pickerSelect = picker?.querySelector(
        'select[aria-label="Switch session"]'
      ) as HTMLSelectElement;
      expect(pickerSelect, 'picker select present').to.exist;
      expect(pickerSelect.value).to.equal('runtime-session-2');
      expect(pickerSelect.options.length).to.equal(2);
      expect((picker?.textContent || '').replace(/\s+/g, ' ')).to.contain(
        '2 sessions'
      );
    });

    it('re-expands the list from the picker bar toggle', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, secondSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      el.shadowRoot!.querySelector('session-list-panel')!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: 'runtime-session-1' },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => el.shadowRoot?.querySelector('.session-picker-bar'),
        'picker bar did not appear after collapse animation',
        { timeout: 3000 }
      );
      const toggle = el.shadowRoot?.querySelector(
        'sl-icon-button[label="Show session list"]'
      ) as HTMLElement;
      expect(toggle, 'expand toggle present').to.exist;
      toggle.click();
      await el.updateComplete;
      expect(el.shadowRoot?.querySelector('session-list-panel')).to.exist;
      expect(el.shadowRoot?.querySelector('.session-picker-bar')).to.not.exist;
    });

    it('switches sessions from the picker dropdown while staying collapsed', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, secondSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      el.shadowRoot!.querySelector('session-list-panel')!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: 'runtime-session-1' },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () =>
          el.shadowRoot?.querySelector('select[aria-label="Switch session"]'),
        'picker select did not appear after collapse animation',
        { timeout: 3000 }
      );
      const pickerSelect = el.shadowRoot?.querySelector(
        'select[aria-label="Switch session"]'
      ) as HTMLSelectElement;
      pickerSelect.value = 'runtime-session-2';
      pickerSelect.dispatchEvent(new Event('change'));
      await el.updateComplete;
      expect((el as any).activeSessionId).to.equal('runtime-session-2');
      // Still collapsed: switching within the picker is inspect intent too.
      expect(el.shadowRoot?.querySelector('.session-picker-bar')).to.exist;
    });

    it('animates the collapse: column shrinks shut before the picker swap', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, secondSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      el.shadowRoot!.querySelector('session-list-panel')!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: 'runtime-session-2' },
          bubbles: true,
          composed: true,
        })
      );
      await el.updateComplete;
      // Mid-animation: the sidebar is still mounted but its grid column is
      // transitioning shut (sidebar-anim-closed), teaching where the list
      // goes. The picker bar must NOT appear until the column has closed.
      const observer = el.shadowRoot?.querySelector('.observer');
      expect(
        observer?.classList.contains('sidebar-anim-closed'),
        'collapse animates via sidebar-anim-closed'
      ).to.equal(true);
      expect(el.shadowRoot?.querySelector('session-list-panel')).to.exist;
      expect(el.shadowRoot?.querySelector('.session-picker-bar')).to.not.exist;
      // After the animation the DOM swaps to the picker bar.
      await waitUntil(
        () => el.shadowRoot?.querySelector('.session-picker-bar'),
        'picker bar did not appear after collapse animation',
        { timeout: 3000 }
      );
      expect(el.shadowRoot?.querySelector('session-list-panel')).to.not.exist;
    });

    it('ships the sidebar motion behind the reduced-motion guard', () => {
      const styles = ((ctor: unknown) =>
        (ctor as { styles: Array<{ cssText: string }> }).styles)(
        customElements.get('preloop-session-observer')
      );
      const text = styles.map((style) => style.cssText).join('\n');
      // The grid-column transition and picker fade-in exist only inside the
      // no-preference media block, so reduced-motion users get instant swaps.
      const noPreferenceBlock = text
        .split('@media (prefers-reduced-motion: no-preference)')
        .slice(1)
        .join('\n');
      expect(noPreferenceBlock).to.contain('grid-template-columns 250ms');
      expect(noPreferenceBlock).to.contain('picker-bar-enter');
    });
  });

  describe('Optimize first-use hint', () => {
    beforeEach(() => {
      localStorage.removeItem('optimize_hint_dismissed');
    });

    async function createObserverWithOptimization() {
      return (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .features=${{ optimization: true }}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
    }

    it("shows the hint with the session's real ledger numbers", async () => {
      const el = await createObserverWithOptimization();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.optimize-hint'),
        'hint bar did not render',
        { timeout: 3000 }
      );
      const hint = el.shadowRoot?.querySelector('.optimize-hint');
      const text = (hint?.textContent || '').replace(/\s+/g, ' ');
      expect(text).to.contain('This session used 1,300 tokens ($0.42).');
      expect(text).to.contain(
        'Optimize finds where they went and suggests cuts. You verify each one by replaying the session, without touching your agent.'
      );
      expect(text).to.contain('Try Optimize');
    });

    it('folds the hint into the session toolbar, with no box of its own', async () => {
      const el = await createObserverWithOptimization();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.optimize-hint'),
        'hint bar did not render',
        { timeout: 3000 }
      );
      const hint = el.shadowRoot!.querySelector(
        '.optimize-hint'
      ) as HTMLElement;
      expect(hint.closest('.toolbar'), 'hint inside the toolbar').to.exist;
      const hintStyle = getComputedStyle(hint);
      expect(hintStyle.borderLeftWidth).to.equal('0px');
      expect(hintStyle.backgroundColor).to.equal('rgba(0, 0, 0, 0)');
      // Depth limit two: the toolbar is a row in the card, not a filled box.
      const toolbar = el.shadowRoot!.querySelector('.toolbar') as HTMLElement;
      const toolbarStyle = getComputedStyle(toolbar);
      expect(toolbarStyle.backgroundColor).to.equal('rgba(0, 0, 0, 0)');
      expect(toolbarStyle.borderTopWidth).to.equal('0px');
    });

    it('does not show the hint when optimization is disabled', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await el.updateComplete;
      expect(el.shadowRoot?.querySelector('.optimize-hint')).to.not.exist;
    });

    it('does not show the hint once dismissed (persisted per user)', async () => {
      localStorage.setItem('optimize_hint_dismissed', 'true');
      const el = await createObserverWithOptimization();
      await el.updateComplete;
      expect(el.shadowRoot?.querySelector('.optimize-hint')).to.not.exist;
    });

    it('dismissing via × persists and removes the bar', async () => {
      const el = await createObserverWithOptimization();
      await waitUntil(() => el.shadowRoot?.querySelector('.optimize-hint'));
      (
        el.shadowRoot?.querySelector(
          '.optimize-hint-dismiss'
        ) as HTMLButtonElement
      ).click();
      await el.updateComplete;
      expect(el.shadowRoot?.querySelector('.optimize-hint')).to.not.exist;
      expect(localStorage.getItem('optimize_hint_dismissed')).to.equal('true');
    });

    it('Try Optimize opens the drawer and retires the hint for good', async () => {
      const el = await createObserverWithOptimization();
      await waitUntil(() => el.shadowRoot?.querySelector('.optimize-hint'));
      (
        el.shadowRoot?.querySelector('.optimize-hint-link') as HTMLElement
      ).click();
      await el.updateComplete;
      expect((el as any).replayMode).to.equal('optimize');
      expect(el.shadowRoot?.querySelector('.optimize-hint')).to.not.exist;
      expect(localStorage.getItem('optimize_hint_dismissed')).to.equal('true');
    });

    it('ships its entry motion behind the reduced-motion guard', () => {
      const styles = ((el: unknown) =>
        (el as { styles: Array<{ cssText: string }> }).styles)(
        customElements.get('preloop-session-observer')
      );
      const text = styles.map((s) => s.cssText).join('\n');
      expect(text).to.contain('@media (prefers-reduced-motion: reduce)');
      expect(text).to.contain('@media (prefers-reduced-motion: no-preference)');
      expect(text).to.contain('optimize-hint-enter');
    });
  });

  describe('URL-synced replay mode', () => {
    const restoreUrl = () =>
      window.history.replaceState({}, '', window.location.pathname);

    afterEach(restoreUrl);

    it('initializes replay mode from the URL when syncModeToUrl is set', async () => {
      window.history.replaceState(
        {},
        '',
        `${window.location.pathname}?replay=replay`
      );
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .syncModeToUrl=${true}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      expect((el as any).replayMode).to.equal('replay');
    });

    it('writes the replay mode to the URL on change', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .syncModeToUrl=${true}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      const findTab = (label: string) =>
        Array.from(
          el.shadowRoot?.querySelectorAll<HTMLElement>(
            'sl-button, .session-modes button'
          ) || []
        ).find((button) => button.textContent?.trim() === label);

      findTab('Replay')!.click();
      await el.updateComplete;
      expect(
        new URLSearchParams(window.location.search).get('replay')
      ).to.equal('replay');

      // Returning to the default mode clears the param to keep URLs clean.
      findTab('Requests')!.click();
      await el.updateComplete;
      expect(new URLSearchParams(window.location.search).get('replay')).to.be
        .null;
    });

    it('keeps conversation when a turn is linked', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          defaultReplayMode="conversation"
          .sessions=${[session]}
          .selectedSessionId=${session.id}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        'Session did not load',
        { timeout: 3000 }
      );
      expect((el as any).replayMode).to.equal('conversation');

      el.focusTurnId = 'event-1';
      await waitUntil(
        () => Boolean(el.shadowRoot?.querySelector('session-chat-view')),
        'Conversation did not render',
        { timeout: 3000 }
      );
      const panel = el.shadowRoot?.querySelector(
        'session-chat-view'
      ) as HTMLElement & { focusTurnId: string | null };
      expect(panel.focusTurnId).to.equal('event-1');
    });

    it('asks for a linked note with the session activity', async () => {
      // A note older than the recent activity page is only on the page
      // when the read names it, and the link has to land on it.
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .focusTurnId=${'note-7'}
          .selectedSessionId=${session.id}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((call) => String(call.args[0]).includes('/activity')),
        'Activity was never read',
        { timeout: 3000 }
      );
      const activityUrl = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .find((url) => url.includes('/activity'))!;
      expect(activityUrl).to.contain('around=note-7');
      expect(el).to.exist;
    });

    it('reads activity again for another note in a loaded session', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .focusTurnId=${'note-1'}
          .selectedSessionId=${session.id}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      const activityUrls = () =>
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => url.includes('/activity'));
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        'Session did not load',
        { timeout: 3000 }
      );
      el.focusTurnId = 'note-2';
      await waitUntil(
        () => activityUrls().some((url) => url.includes('around=note-2')),
        'Opening another note did not read activity again',
        { timeout: 3000 }
      );
      expect(activityUrls()[0]).to.contain('around=note-1');
    });

    it('drops a stale activity answer for an earlier linked note', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .selectedSessionId=${session.id}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;
      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        'Session did not load',
        { timeout: 3000 }
      );
      let releaseOld: () => void = () => {};
      const oldGate = new Promise<void>((resolve) => {
        releaseOld = resolve;
      });
      const noteRow = (id: string) => ({
        activity_type: 'agent_control_message',
        timestamp: '2026-03-09T19:00:00Z',
        title: 'Operator message',
        summary: `note ${id}`,
        status: 'delivered',
        metadata: { kind: 'operator_note', note_id: id },
      });
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      fetchStub.withArgs(sinon.match(/around=note-a/)).callsFake(async () => {
        await oldGate;
        return json({ items: [noteRow('note-a')] });
      });
      fetchStub
        .withArgs(sinon.match(/around=note-b/))
        .callsFake(async () => json({ items: [noteRow('note-b')] }));
      el.focusTurnId = 'note-a';
      await el.updateComplete;
      el.focusTurnId = 'note-b';
      const loaded = () =>
        ((el as any).loadedActivity[session.id] || []) as Array<{
          summary?: string;
        }>;
      await waitUntil(
        () => loaded().some((row) => row.summary === 'note note-b'),
        'The newer note never loaded',
        { timeout: 3000 }
      );
      releaseOld();
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(loaded().map((row) => row.summary)).to.deep.equal(['note note-b']);
    });

    it('ignores an invalid replay param', async () => {
      window.history.replaceState(
        {},
        '',
        `${window.location.pathname}?replay=bogus`
      );
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .syncModeToUrl=${true}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      expect((el as any).replayMode).to.equal('timeline');
      // The stale param is scrubbed on init so the URL never advertises a
      // mode that is not actually active.
      expect(
        new URLSearchParams(window.location.search).get('replay')
      ).to.equal(null);
    });
  });
  describe('talking from the session widget', () => {
    it('names the read-only tab Conversation, not Chat', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      const labels = Array.from(
        el.shadowRoot?.querySelectorAll<HTMLElement>(
          'sl-button, .session-modes button'
        ) || []
      ).map((button) => button.textContent?.trim());
      expect(labels).to.include('Conversation');
      expect(labels).to.not.include('Chat');
    });

    it('still honours ?replay=conversation', async () => {
      window.history.replaceState(
        {},
        '',
        `${window.location.pathname}?replay=conversation`
      );
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
          .syncModeToUrl=${true}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      expect((el as any).replayMode).to.equal('conversation');
      window.history.replaceState({}, '', window.location.pathname);
    });

    it('offers Talk only when the host view knows the agent', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      expect(el.shadowRoot!.querySelector('talk-button')).to.not.exist;

      el.talkAgent = {
        id: 'agent-1',
        display_name: 'Hermes',
        agent_kind: 'hermes',
        control_state: 'plugin_connected',
        control_enabled: true,
        control_online: true,
        control_capabilities: ['send_text_prompt'],
      } as any;
      await el.updateComplete;

      const talkButton = el.shadowRoot!.querySelector('talk-button');
      expect(talkButton).to.exist;
      const button = talkButton!.querySelector('sl-button');
      expect(button).to.exist;
      expect(button!.hasAttribute('disabled')).to.be.false;
    });

    it('disables Talk when the agent has no Agent Control plugin', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );
      el.talkAgent = {
        id: 'agent-1',
        display_name: 'Hermes',
        agent_kind: 'hermes',
        control_state: 'install_pending',
        control_enabled: false,
        control_online: false,
        control_capabilities: [],
      } as any;
      await el.updateComplete;

      const button = el
        .shadowRoot!.querySelector('talk-button')!
        .querySelector('sl-button');
      expect(button!.hasAttribute('disabled')).to.be.true;
    });
  });

  describe('finished sessions', () => {
    const endedSession = {
      ...session,
      id: 'runtime-session-ended',
      ended_at: '2026-03-09T21:00:00Z',
      is_active_now: false,
      activity_status: 'ended',
      last_activity_at: '2026-03-09T21:00:00Z',
    };

    function toolbarText(el: PreloopSessionObserver): string {
      return deepText(el.shadowRoot!.querySelector('.toolbar'));
    }

    it('offers follow and End session while the session runs', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[{ ...session, turn_state: 'working', last_activity_at: new Date().toISOString(), last_request_at: new Date().toISOString() }]}
          .features=${{ endSession: true }}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );

      const text = toolbarText(el);
      expect(text).to.include('Following live');
      expect(text).to.include('End session');
      expect(el.shadowRoot!.querySelector('.toolbar .live-indicator')).to.exist;
    });

    it('shows neither follow nor End session once the session has ended', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[endedSession]}
          .features=${{ endSession: true }}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );

      const text = toolbarText(el);
      expect(text).to.not.include('Following live');
      expect(text).to.not.include('Pause follow');
      expect(text).to.not.include('Follow live');
      expect(text).to.not.include('End session');
      expect(el.shadowRoot!.querySelector('.toolbar .live-indicator')).to.not
        .exist;
      // The rest of the toolbar is still there: a finished session is still
      // readable.
      expect(text).to.include('Refresh');
    });

    it('still offers End session on a quiet session that has not ended', async () => {
      // Registry rule (src/actions/runtime-session-actions.ts): only 'ended'
      // closes a session. An idle one has stopped streaming, so Follow goes
      // away, but there is still a session to end.
      const idleSession = {
        ...session,
        id: 'runtime-session-idle',
        is_active_now: false,
        activity_status: 'idle',
      };
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[idleSession]}
          .features=${{ endSession: true }}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => deepText(el.shadowRoot).includes('Build a widget'),
        '',
        { timeout: 3000 }
      );

      const text = toolbarText(el);
      expect(text).to.not.include('Following live');
      expect(text).to.include('End session');
    });

    it('asks for confirmation in the console dialog, not window.confirm', async () => {
      const confirmStub = sinon.stub(window, 'confirm').returns(false);
      try {
        const el = (await fixture(
          html`<preloop-session-observer
            .sessions=${[session]}
            .features=${{ endSession: true }}
          ></preloop-session-observer>`
        )) as PreloopSessionObserver;

        await waitUntil(
          () => deepText(el.shadowRoot).includes('Build a widget'),
          '',
          { timeout: 3000 }
        );

        const endButton = Array.from(
          el.shadowRoot!.querySelectorAll('.toolbar sl-button')
        ).find((button) => (button.textContent || '').includes('End session'));
        expect(endButton, 'End session button').to.exist;
        // Refresh lives in the overflow menu, never beside End session (#1689).
        const toolbarLabels = Array.from(
          el.shadowRoot!.querySelectorAll('.mode-row > sl-button')
        ).map((button) => (button.textContent || '').trim());
        expect(toolbarLabels).to.not.include('Refresh');
        expect(
          el.shadowRoot!.querySelector(
            'sl-dropdown.more-actions [data-testid="session-refresh"]'
          )
        ).to.exist;
        expect(endButton!.getAttribute('variant')).to.equal('danger');
        expect(endButton!.hasAttribute('outline')).to.be.true;

        // DESIGN "Destructive actions": a larger gap than the row's own, so
        // End session is not a neighbour of Refresh. The Shoelace theme is
        // not loaded in the test page, so the spacing tokens are set here.
        el.style.setProperty('--sl-spacing-small', '12px');
        el.style.setProperty('--sl-spacing-large', '20px');
        await el.updateComplete;
        const row = endButton!.closest('.mode-row') as HTMLElement;
        const rowGap = parseFloat(getComputedStyle(row).columnGap || '0');
        const gapBefore = parseFloat(
          getComputedStyle(endButton as HTMLElement).marginLeft || '0'
        );
        expect(rowGap).to.equal(12);
        expect(gapBefore).to.be.greaterThan(rowGap);

        (endButton as HTMLElement).click();
        await waitUntil(
          () => Boolean(document.body.querySelector('confirm-dialog')),
          '',
          { timeout: 3000 }
        );

        expect(confirmStub.called).to.be.false;
        const dialog = document.body.querySelector('confirm-dialog')!;
        await (dialog as unknown as { updateComplete: Promise<void> })
          .updateComplete;
        const dialogText = deepText(dialog.shadowRoot);
        expect(dialogText).to.include('End session');
        // The dialog describes the end action the API performs and no more:
        // it revokes the session's runtime keys, it does not stop an agent.
        expect(dialogText).to.include(
          'Keys issued for this session are revoked'
        );
        // Whether another key keeps working is unknown here, so it says so.
        expect(dialogText).to.include('Any other key the agent uses keeps');
        expect(dialogText).to.not.include('The agent stops running it');
      } finally {
        confirmStub.restore();
        resetConfirmDialogForTests();
      }
    });
  });

  describe('a session outside the plan analytics window', () => {
    /**
     * The gate that matters here is the one on the path a person actually
     * takes: selecting a session whose whole activity predates the plan's
     * window. The server refuses that with its own sentence, and the modal
     * follows the click, never the automatic first selection.
     */
    const oldSession = { ...session, id: 'runtime-session-old' };
    const REFUSAL =
      "This session has no activity within your plan's analytics history.";
    let seenModals: CustomEvent[];
    const onModal = (event: Event) => seenModals.push(event as CustomEvent);

    beforeEach(() => {
      seenModals = [];
      window.addEventListener('show-upgrade-modal', onModal);
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes(oldSession.id) && url.includes('/activity')) {
          return new Response(
            JSON.stringify({
              detail: {
                code: 'analytics_history_unavailable',
                available_from: '2026-03-01T00:00:00Z',
                message: REFUSAL,
              },
            }),
            { status: 403, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/gateway-events')) {
          return new Response(JSON.stringify({ logs: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/approval-requests')) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    });

    afterEach(() => {
      window.removeEventListener('show-upgrade-modal', onModal);
    });

    it('states the server sentence and stays silent on the first load', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[oldSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(() => deepText(el.shadowRoot).includes(REFUSAL), '', {
        timeout: 3000,
      });
      // Auto-selection is not a person asking for anything, so no paywall.
      expect(seenModals).to.have.length(0);
    });

    it('opens the upgrade modal when a person selects that session', async () => {
      const el = (await fixture(
        html`<preloop-session-observer
          .sessions=${[session, oldSession]}
        ></preloop-session-observer>`
      )) as PreloopSessionObserver;

      await waitUntil(
        () => !!el.shadowRoot?.querySelector('session-list-panel'),
        '',
        { timeout: 3000 }
      );
      el.shadowRoot!.querySelector('session-list-panel')!.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: oldSession.id },
        })
      );

      await waitUntil(() => seenModals.length > 0, '', { timeout: 3000 });
      expect(seenModals[0].detail.feature).to.equal('analytics_window_days');
      expect(deepText(el.shadowRoot)).to.include(REFUSAL);
    });
  });
});

describe('PreloopSessionObserver session approvals', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;

  const session = {
    id: 'runtime-session-1',
    session_source_type: 'claude_code',
    session_source_id: 'workspace-42',
    session_reference: 'claude-session-42',
    runtime_principal_name: 'Claude Workspace',
    started_at: '2026-03-09T18:00:00Z',
    last_activity_at: '2026-03-09T20:00:00Z',
    ended_at: null,
    latest_model_alias: 'anthropic/claude-sonnet-4',
    latest_provider_name: 'Anthropic',
    is_active_now: true,
    activity_status: 'active_now',
    total_requests: 1,
    successful_requests: 1,
    failed_requests: 0,
    token_usage: { prompt_tokens: 10, completion_tokens: 1, total_tokens: 11 },
    estimated_cost: 0.01,
    last_request_at: '2026-03-09T20:00:00Z',
  };

  const subscriptions: Array<{
    topic: string;
    handler: (message: { payload?: Record<string, unknown> }) => void;
  }> = [];

  beforeEach(() => {
    subscriptions.length = 0;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(
        (
          topic: string,
          handler: (message: { payload?: Record<string, unknown> }) => void
        ) => {
          subscriptions.push({ topic, handler });
          return () => undefined;
        }
      );
    sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .returns(() => undefined);
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTED);
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/approval-requests')) {
        return new Response(
          JSON.stringify([
            {
              id: 'req-1',
              status: 'pending',
              requested_at: '2026-03-09T20:00:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/gateway-events')) {
        return new Response(
          JSON.stringify({ logs: [], pagination: { has_more: false } }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/activity')) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    sinon.restore();
    localStorage.clear();
  });

  function approvalCalls(): string[] {
    return fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/approval-requests'));
  }

  function approvalsHandler(): (message: {
    payload?: Record<string, unknown>;
  }) => void {
    return subscriptions.find((entry) => entry.topic === 'approvals')!.handler;
  }

  async function mount(): Promise<PreloopSessionObserver> {
    // Conversation is the only mode that renders the chat view; the default
    // timeline would render the replay panel and answer nothing. Set
    // `defaultReplayMode` rather than `replayMode`: connectedCallback reads
    // the mode from the URL and overwrites whatever the element was given.
    const el = (await fixture(
      html`<preloop-session-observer
        defaultReplayMode="conversation"
        .sessions=${[session]}
      ></preloop-session-observer>`
    )) as PreloopSessionObserver;
    await waitUntil(() => approvalCalls().length > 0, '', { timeout: 3000 });
    return el;
  }

  function activityCalls(): string[] {
    return fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/activity'));
  }

  function runtimeSessionsHandler(): (message: {
    payload?: Record<string, unknown>;
  }) => void {
    return subscriptions.find((entry) => entry.topic === 'runtime_sessions')!
      .handler;
  }

  it('does not wait for a request whose agent has gone', async () => {
    const el = await mount();
    const waiting = () =>
      (
        el.shadowRoot!.querySelector('session-chat-view') as unknown as {
          pendingApprovals: unknown[];
        } | null
      )?.pendingApprovals.length;
    await waitUntil(() => waiting() === 1, 'a live request waits');

    fetchStub.callsFake(async (input: RequestInfo | URL) =>
      String(input).includes('/approval-requests')
        ? new Response(
            JSON.stringify([
              {
                id: 'req-1',
                status: 'pending',
                rule_context: { caller_stopped_at: '2026-03-09T20:01:00Z' },
              },
            ])
          )
        : new Response('{}')
    );
    approvalsHandler()({
      payload: { runtime_session_id: 'runtime-session-1' },
    });
    await waitUntil(() => waiting() === 0, 'nothing waits any more');
  });

  it('re-reads the open session timeline at once when an operator message lands', async () => {
    await mount();
    await waitUntil(() => activityCalls().length > 0, '', { timeout: 3000 });
    const before = activityCalls().length;

    runtimeSessionsHandler()({
      payload: {
        runtime_session_id: 'runtime-session-1',
        activity_type: 'agent_control_message',
        status: 'delivered',
        summary: 'recount zone B',
        metadata: { kind: 'operator_command', command_id: 'cmd-1' },
      },
    });

    // Immediately, not after the 500 ms scope refresh.
    await waitUntil(() => activityCalls().length > before, '', {
      timeout: 200,
    });
    expect(activityCalls()[activityCalls().length - 1]).to.contain(
      'runtime-session-1'
    );
  });

  it('does not re-read the timeline for another session or other activity', async () => {
    await mount();
    await waitUntil(() => activityCalls().length > 0, '', { timeout: 3000 });
    const before = activityCalls().length;

    runtimeSessionsHandler()({
      payload: {
        runtime_session_id: 'another-session',
        activity_type: 'agent_control_message',
      },
    });
    runtimeSessionsHandler()({
      payload: {
        runtime_session_id: 'runtime-session-1',
        tool_name: 'Read',
        status: 'allowed',
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 100));

    expect(activityCalls().length).to.equal(before);
  });

  it('subscribes to the approvals topic, which is where "wait for me" arrives', async () => {
    await mount();

    expect(subscriptions.some((entry) => entry.topic === 'approvals')).to.equal(
      true
    );
  });

  it('scopes the approval read to the session it is showing', async () => {
    await mount();

    expect(approvalCalls()[0]).to.contain(
      'runtime_session_id=runtime-session-1'
    );
    expect(approvalCalls()[0]).to.contain('status=pending');
  });

  it('re-reads when an approval event names the active session', async () => {
    await mount();
    const before = approvalCalls().length;

    approvalsHandler()({
      payload: { runtime_session_id: 'runtime-session-1' },
    });
    await waitUntil(() => approvalCalls().length > before, '', {
      timeout: 3000,
    });

    expect(approvalCalls().length).to.be.greaterThan(before);
  });

  it('ignores an approval event for a session nobody is watching', async () => {
    await mount();
    // Opening the watched session reads its own approvals on its own
    // schedule: the observer's pending list, plus the live activity line's
    // history and pending page. Those three are in flight when mount
    // returns. Snapshot only after they have been issued, or the last one
    // lands in the wait below and looks like this event refreshed a session
    // nobody is watching.
    await waitUntil(() => approvalCalls().length >= 3, '', { timeout: 3000 });
    const before = approvalCalls().length;

    approvalsHandler()({
      payload: { runtime_session_id: 'some-other-session' },
    });
    // Give an (incorrect) refetch a chance to land before asserting.
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(approvalCalls().length).to.equal(before);
    expect(
      approvalCalls().some((url) => url.includes('some-other-session'))
    ).to.equal(false);
  });

  it('tells the conversation it is waiting on a decision', async () => {
    const observer = await mount();
    await observer.updateComplete;

    const chat = observer.shadowRoot!.querySelector('session-chat-view') as
      | (HTMLElement & {
          pendingApprovals?: Array<{ id: string; status: string }>;
        })
      | null;
    expect(chat).to.not.equal(null);
    // Wait for the state, not for the request: the read is async, so
    // asserting that a fetch happened can pass before the render.
    await waitUntil(() => (chat!.pendingApprovals?.length ?? 0) > 0, '', {
      timeout: 3000,
    });
    expect(chat!.pendingApprovals?.map((row) => row.id)).to.deep.equal([
      'req-1',
    ]);
  });
});
