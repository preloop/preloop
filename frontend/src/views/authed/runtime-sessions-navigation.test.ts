// Capture the test runner session before the router changes the URL.
import { setViewport } from '@web/test-runner-commands';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { Router } from '../../router';
import { mockApi, type MockApi } from '../../test-helpers/capability-api';
import { invalidateApiCaches } from '../../api';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../../services/unified-websocket-manager';
import { runtimeSessionPathRedirect } from '../../utils/runtime-session-route';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import './runtime-sessions-view';
import type { RuntimeSessionsView } from './runtime-sessions-view';

describe('Session route navigation', () => {
  let api: MockApi;
  let router: Router;
  let connect: sinon.SinonStub;
  let outlet: HTMLElement;
  const sessions = [
    {
      id: 'child-session',
      title: 'Review the changes',
      parent_session_id: 'parent-session',
    },
    {
      id: 'parent-session',
      title: 'Prepare the release',
      parent_session_id: null,
    },
  ].map((session) => ({
    ...session,
    session_source_type: 'claude_code',
    session_reference: session.id,
    started_at: '2026-11-01T12:00:00Z',
    last_activity_at: '2026-11-01T12:05:00Z',
    activity_status: 'ended',
    total_requests: 0,
    token_usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
  }));

  beforeEach(async () => {
    invalidateApiCaches();
    await setViewport({ width: 1280, height: 900 });
    localStorage.setItem('accessToken', 'test-token');
    connect = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    api = mockApi({
      routes: [
        { path: '/api/v1/approval-requests', body: [] },
        {
          path: '/api/v1/runtime-sessions',
          body: { items: sessions, total: 2 },
        },
        ...sessions.map((session) => ({
          path: `/api/v1/runtime-sessions/${session.id}`,
          body: { session, usage_by_model: [] },
        })),
      ],
      fallback: { status: 200, body: { items: [], total: 0 } },
    });
    outlet = await fixture<HTMLElement>(html`<div></div>`);
    router = new Router(outlet);
    await router.setRoutes(
      [
        {
          path: '/console/runtime-sessions',
          component: 'runtime-sessions-view',
        },
        {
          path: '/console/runtime-sessions/:sessionId',
          action: (context, commands) =>
            commands.redirect(
              runtimeSessionPathRedirect(
                context.params.sessionId,
                context.search,
                context.hash
              )
            ),
        },
      ],
      true
    );
  });

  afterEach(() => {
    router.unsubscribe();
    outlet.replaceChildren();
    api.restore();
    connect.restore();
    localStorage.removeItem('accessToken');
    history.replaceState({}, '', '/');
  });

  async function expectSession(title: string): Promise<void> {
    await waitUntil(() => {
      const view = outlet.querySelector('runtime-sessions-view');
      const observer = view?.shadowRoot?.querySelector(
        'preloop-session-observer'
      );
      return (
        observer?.shadowRoot
          ?.querySelector('#session-title')
          ?.textContent?.trim() === title
      );
    }, `Session heading did not change to ${title}`);
  }

  it('uses the Find address for a row from the older list and drops private search words', async () => {
    setNewConsoleForTest(true);
    try {
      await router.render('/console/runtime-sessions?q=sample&range=last-7', {
        history: 'push',
      });
      const view = outlet.firstElementChild as RuntimeSessionsView;
      const link = new URL(
        view['searchSessionHref']('child-session'),
        location.origin
      );
      expect(link.pathname).to.equal('/console/sessions');
      expect(link.searchParams.get('sessionId')).to.equal('child-session');
      expect(link.searchParams.get('range')).to.equal('last-7');
      expect(link.searchParams.has('q')).to.be.false;
      view['selectSession']('child-session');
      expect(location.pathname).to.equal('/console/sessions');
      expect(location.search).not.to.contain('sample');
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('focuses the selected title when Find reuses a list or opens a linked reader', async () => {
    for (const fromList of [false, true]) {
      if (fromList) {
        await router.render('/console/runtime-sessions', { history: 'push' });
        await waitUntil(() =>
          outlet.firstElementChild?.shadowRoot?.querySelector(
            'preloop-session-observer'
          )
        );
      }
      const row = sessions[fromList ? 1 : 0];
      await router.render('/console/runtime-sessions?sessionId=' + row.id, {
        history: 'push',
      });
      const view = outlet.firstElementChild as RuntimeSessionsView;
      await view.focusSelectedDetail();
      await expectSession(row.title);
      const observer = view.shadowRoot!.querySelector(
        'preloop-session-observer'
      )!;
      await waitUntil(
        () => observer.shadowRoot!.activeElement?.id === 'session-title'
      );
    }
  });

  it('follows the Parent link on the reused view and restores Back and Forward', async () => {
    await router.render('/console/runtime-sessions?sessionId=child-session', {
      history: 'push',
    });
    await expectSession('Review the changes');
    expect(api.callsTo('/api/v1/runtime-sessions')).to.have.length(0);
    const view = outlet.firstElementChild as RuntimeSessionsView;
    const observer = view.shadowRoot!.querySelector(
      'preloop-session-observer'
    )!;
    observer
      .shadowRoot!.querySelector<HTMLAnchorElement>('[data-parent-session]')!
      .click();
    await waitUntil(() => location.search === '?sessionId=parent-session');
    await expectSession('Prepare the release');
    expect(api.callsTo('/api/v1/runtime-sessions')).to.have.length(0);
    expect(outlet.firstElementChild).to.equal(view);
    await waitUntil(
      () =>
        api.callsTo('/api/v1/runtime-sessions/parent-session/gateway-events')
          .length > 0
    );
    history.back();
    await expectSession('Review the changes');
    expect(api.callsTo('/api/v1/runtime-sessions')).to.have.length(0);
    history.forward();
    await expectSession('Prepare the release');
    expect(api.callsTo('/api/v1/runtime-sessions')).to.have.length(0);
  });

  for (const scenario of [
    'allowed',
    'no permission',
    'note only',
    'offline',
    'wrong agent',
    'no capability',
  ]) {
    it(`gates session-bound takeover on a direct link (${scenario})`, async () => {
      api.restore();
      const session = {
        ...sessions[0],
        activity_status: 'active_now',
        agent_id: 'managed-session-agent',
      };
      const control = {
        runtime_session_id: session.id,
        managed_agent_id:
          scenario === 'wrong agent' ? 'other' : session.agent_id,
        mode: scenario === 'note only' ? 'note' : 'command',
      };
      const controlPath = `/api/v1/runtime-sessions/${session.id}/control`;
      api = mockApi({
        profile: {
          permissions:
            scenario === 'no permission'
              ? []
              : ['control_managed_agent', 'view_agents'],
        },
        routes: [
          { path: `/api/v1/runtime-sessions/${session.id}`, body: { session } },
          { path: controlPath, body: control },
          {
            path: `/api/v1/agents/${session.agent_id}`,
            body: {
              agent: {
                id: session.agent_id,
                control_enabled: true,
                control_online: scenario !== 'offline',
                control_capabilities:
                  scenario === 'no capability' ? [] : ['send_text_prompt'],
              },
            },
          },
          { path: '/api/v1/approval-requests', body: [] },
        ],
        fallback: { status: 200, body: { items: [], total: 0 } },
      });
      const states = sinon.spy(unifiedWebSocketManager, 'onStateChange');
      try {
        await router.render(
          '/console/runtime-sessions?sessionId=child-session',
          { history: 'push' }
        );
        await expectSession('Review the changes');
        const view = outlet.firstElementChild as RuntimeSessionsView;
        const observer = view.shadowRoot!.querySelector(
          'preloop-session-observer'
        )!;
        const takeover = () =>
          observer.shadowRoot!.querySelector('[data-session-takeover]');
        if (scenario !== 'no permission')
          await waitUntil(() => api.callsTo(controlPath).length === 1);
        if (scenario === 'allowed') {
          await waitUntil(() => !!takeover());
          expect(takeover()!.getAttribute('href')).to.equal(
            '/console/agents/managed-session-agent/talk?session=child-session&source=runtime-sessions'
          );
          const notify = (state: ConnectionState) =>
            states.getCalls().forEach((call) => call.args[0](state));
          notify(ConnectionState.RECONNECTING);
          await waitUntil(() => !takeover());
          control.mode = 'note';
          notify(ConnectionState.CONNECTED);
          await waitUntil(() => api.callsTo(controlPath).length === 2);
        }
        await new Promise((resolve) => requestAnimationFrame(resolve));
        expect(takeover()).to.be.null;
        if (scenario === 'no permission')
          expect(api.callsTo(controlPath)).to.be.empty;
        expect(api.calls.filter((call) => call.method === 'POST')).to.be.empty;
      } finally {
        states.restore();
      }
    });
  }

  it('opens a session outside the list through the path redirect', async () => {
    api.restore();
    api = mockApi({
      routes: [
        { path: '/api/v1/approval-requests', body: [] },
        {
          path: '/api/v1/runtime-sessions',
          body: { items: [sessions[0]], total: 1 },
        },
        ...sessions.map((session) => ({
          path: `/api/v1/runtime-sessions/${session.id}`,
          body: { session, usage_by_model: [] },
        })),
      ],
      fallback: { status: 200, body: { items: [], total: 0 } },
    });
    await router.render('/console/runtime-sessions?sessionId=child-session', {
      history: 'push',
    });
    await expectSession('Review the changes');
    const view = outlet.firstElementChild;
    await router.render('/console/runtime-sessions/parent-session', {
      history: 'push',
    });
    await expectSession('Prepare the release');
    expect(outlet.firstElementChild).to.equal(view);
    expect(location.search).to.equal('?sessionId=parent-session');
  });
  it('accepts a pinned account row only for the selected session', async () => {
    await router.render('/console/runtime-sessions?sessionId=child-session', {
      history: 'push',
    });
    await expectSession('Review the changes');
    const view = outlet.firstElementChild as RuntimeSessionsView;
    const root = view.shadowRoot!;
    const observer = root.querySelector('preloop-session-observer')!;
    expect(api.callsTo('/api/v1/runtime-sessions')).to.have.length(0);
    const notify = (id: string, run: string) =>
      observer.dispatchEvent(
        new CustomEvent('pinned-session-loaded', {
          detail: { ...sessions[0], id, flow_execution_id: run },
        })
      );
    const runLink = () =>
      root
        .querySelector('run-investigation')
        ?.shadowRoot?.querySelector('a[href*="executions/"]')
        ?.getAttribute('href');
    notify('other', 'run-2');
    await view.updateComplete;
    expect(runLink()).to.be.undefined;
    notify('child-session', 'run-1');
    await waitUntil(() => !!runLink());
    const expected = '/console/flows/executions/run-1?sessionId=child-session';
    expect(runLink()).to.equal(expected);
    // A late response for another session must not displace the pinned row.
    notify('other', 'run-2');
    await view.updateComplete;
    expect(runLink()).to.equal(expected);
  });
});
