import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { Router } from './router';
import {
  fetchWithAuth,
  type AccountOrganization,
  getUserProfile,
  getAccountDetails,
  shareBootAccount,
  recoverNativeReview,
  signOut,
  isSameOriginPath,
  invalidateApiCaches,
  onApiCachesInvalidated,
  AuthedElement,
  getFlowExecutions,
  getFlowSummaries,
  getMCPServers,
  getTools,
  getToolsSummary,
  getFlows,
  getAllFlows,
  getAllFlowSummaries,
  FLOW_SUMMARY_PAGE_SIZE,
  uniqueFlowsById,
  FLOW_LIST_MAX_PAGES,
  createFlow,
  updateFlow,
  FlowRevisionConflictError,
  deleteModelPriceOverride,
  updateModelPriceOverride,
  listProjectsForOrg,
  uploadAvatar,
  validateTrackerToken,
  addTracker,
  updateTracker,
  trackerErrorDetail,
  startCheckout,
  startAnonymousCheckout,
  getPlanChoice,
  recordFreePlanChoice,
  coalesceKey,
  getUsageNudges,
  getAccountGatewayUsageSearch,
  getAccountGatewayUsageSummary,
  getAIModelsUsageOverview,
  getAccountRuntimeSessionActivityTimeline,
  getAccountRuntimeSessions,
  getCostAnalyticsSummary,
  BILLING_SUBSCRIPTION_CHANGED,
  NO_USAGE_NUDGES,
  RATE_LIMIT_FALLBACK_MESSAGE,
} from './api.js';
import {
  HISTORY_UNAVAILABLE_CODE,
  isHistoryUnavailable,
} from './utils/history-window.js';
import { customElement } from 'lit/decorators.js';

// Minimal test element that exposes fetchData for testing
@customElement('test-authed-element')
class TestAuthedElement extends AuthedElement {
  async fetchDataForTest(url: string, options?: RequestInit) {
    return this.fetchData(url, options);
  }
}

describe('api', () => {
  it('unregisters component cache resets after disposal', () => {
    const reset = sinon.spy();
    const unsubscribe = onApiCachesInvalidated(reset);
    try {
      invalidateApiCaches();
      expect(reset.callCount).to.equal(1);
      unsubscribe();
      invalidateApiCaches();
      expect(reset.callCount).to.equal(1);
    } finally {
      unsubscribe();
    }
  });
  let fetchStub: sinon.SinonStub;
  let routerGoStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
    routerGoStub = sinon.stub(Router, 'go');
  });

  afterEach(() => {
    fetchStub.restore();
    routerGoStub.restore();
    localStorage.clear();
  });

  it('only confirms a paused review for the supplied revision', async () => {
    fetchStub.callsFake(
      async () => new Response(JSON.stringify({ id: 'run' }))
    );
    const { signal } = new AbortController();
    const ready = () => true;
    await recoverNativeReview('original', signal, ready);
    await recoverNativeReview('original', signal, ready, 42);
    expect(fetchStub.lastCall.args[1].signal).to.equal(signal);
    const path = '/api/v1/flows/executions/original/recover-native-review';
    expect(fetchStub.firstCall.args[0]).to.equal(path);
    expect(fetchStub.lastCall.args[0]).to.equal(
      path + '?paused_project_revision=42'
    );
    expect(fetchStub.lastCall.args[1].method).to.equal('POST');
  });

  describe('getAccountRuntimeSessions', () => {
    it('passes terminal workspace filtering to the server', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ items: [] }), { status: 200 })
      );
      await getAccountRuntimeSessions({ workspaceId: 'workspace-1' });
      expect(String(fetchStub.lastCall.args[0])).to.contain(
        'workspace_id=workspace-1'
      );
    });

    it('sends the owner filter as owner_user_id', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ items: [] }), { status: 200 })
      );
      await getAccountRuntimeSessions({ ownerUserId: 'user-1', limit: 5 });
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/runtime-sessions');
      expect(url.searchParams.get('owner_user_id')).to.equal('user-1');
      expect(url.searchParams.get('limit')).to.equal('5');
    });

    it('omits the owner filter when none is given', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ items: [] }), { status: 200 })
      );
      await getAccountRuntimeSessions({});
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.searchParams.has('owner_user_id')).to.equal(false);
    });
  });

  describe('getAIModelsUsageOverview', () => {
    const startDate = '2026-03-01T00:00:00Z';

    it('uses the full response only when an older API does not have the projection', async () => {
      const expected = { models: [{ ai_model_id: 'configured-model' }] };
      fetchStub.onFirstCall().resolves(new Response(null, { status: 404 }));
      fetchStub.onSecondCall().resolves(new Response(JSON.stringify(expected)));

      expect(await getAIModelsUsageOverview({ startDate })).to.deep.equal(
        expected
      );
      const urls = fetchStub
        .getCalls()
        .map((call) => new URL(call.args[0], window.location.origin));
      expect(urls.map((url) => url.pathname)).to.deep.equal([
        '/api/v1/ai-models/overview/usage',
        '/api/v1/ai-models/overview',
      ]);
      for (const url of urls) {
        expect(url.searchParams.get('start_date')).to.equal(startDate);
      }
    });

    it('reports server failure without issuing the expensive full read', async () => {
      fetchStub.resolves(new Response(null, { status: 500 }));
      let error: unknown;
      try {
        await getAIModelsUsageOverview({ startDate });
      } catch (caught) {
        error = caught;
      }
      expect(error).to.be.instanceOf(Error);
      expect(fetchStub.callCount).to.equal(1);
    });
  });

  describe('tool catalogue projections', () => {
    it('fetches summaries without requesting full definitions', async () => {
      const rows = [{ name: 'example_tool', schema_tokens_estimate: 42 }];
      fetchStub.resolves(new Response(JSON.stringify(rows), { status: 200 }));
      expect(await getToolsSummary()).to.deep.equal(rows);
      expect(fetchStub.callCount).to.equal(1);
      expect(fetchStub.firstCall.args[0]).to.equal('/api/v1/tools/summary');
    });

    it('preserves the full catalogue route for schema editors', async () => {
      const rows = [{ name: 'example_tool', schema: { type: 'object' } }];
      fetchStub.resolves(new Response(JSON.stringify(rows), { status: 200 }));
      expect(await getTools()).to.deep.equal(rows);
      expect(fetchStub.firstCall.args[0]).to.equal('/api/v1/tools');
    });

    it('reports a failed summary request', async () => {
      fetchStub.resolves(new Response(null, { status: 500 }));
      let error: unknown;
      try {
        await getToolsSummary();
      } catch (caught) {
        error = caught;
      }
      expect(error).to.be.instanceOf(Error);
      expect((error as Error).message).to.equal(
        'Failed to fetch tool summaries'
      );
    });
  });

  describe('flow catalogue projections', () => {
    it('requests lightweight metadata without statistics by default', async () => {
      fetchStub.resolves(new Response('[]', { status: 200 }));
      await getFlowSummaries();
      expect(fetchStub.firstCall.args[0]).to.equal('/api/v1/flows/summary');
    });

    it('selects statistics window and page explicitly', async () => {
      fetchStub.resolves(new Response('[]', { status: 200 }));
      await getFlowSummaries({
        includeStats: true,
        statsSince: '2026-01-01T00:00:00Z',
        skip: 100,
        limit: 100,
      });
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/flows/summary');
      expect(url.searchParams.get('include_stats')).to.equal('true');
      expect(url.searchParams.get('stats_since')).to.equal(
        '2026-01-01T00:00:00Z'
      );
      expect(url.searchParams.get('skip')).to.equal('100');
      expect(url.searchParams.get('limit')).to.equal('100');
    });
  });

  describe('account gateway projections', () => {
    it('retries an older API with the historical tool selector', async () => {
      fetchStub.onFirstCall().resolves(
        new Response(
          JSON.stringify({
            detail: [
              {
                type: 'literal_error',
                input: 'tool_invocations',
                loc: ['query', 'breakdown', 1],
              },
            ],
          }),
          { status: 422 }
        )
      );
      fetchStub.onSecondCall().resolves(new Response('{}', { status: 200 }));
      await getAccountGatewayUsageSummary({
        breakdowns: ['models', 'tool_invocations'],
      });
      expect(fetchStub.callCount).to.equal(2);
      const url = new URL(fetchStub.secondCall.args[0], window.location.origin);
      expect(url.searchParams.getAll('breakdown')).to.deep.equal([
        'models',
        'tools',
      ]);
    });

    it('forwards selected sections without changing the reporting period', async () => {
      fetchStub.resolves(new Response('{}', { status: 200 }));
      await getAccountGatewayUsageSummary({
        startDate: '2026-01-01T00:00:00Z',
        endDate: '2026-01-02T00:00:00Z',
        breakdowns: ['models', 'days'],
      });
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/account/gateway-usage/summary');
      expect(url.searchParams.getAll('breakdown')).to.deep.equal([
        'models',
        'days',
      ]);
      expect(url.searchParams.get('start_date')).to.equal(
        '2026-01-01T00:00:00Z'
      );
      expect(url.searchParams.get('end_date')).to.equal('2026-01-02T00:00:00Z');
    });

    it('requests totals without breakdowns for summary cards', async () => {
      fetchStub.resolves(new Response('{}', { status: 200 }));
      await getAccountGatewayUsageSummary({ includeBreakdown: false });
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.searchParams.get('include_breakdown')).to.equal('false');
      expect(url.searchParams.has('breakdown')).to.equal(false);
    });

    it('lists gateway interactions without the count unless asked (#1582)', async () => {
      fetchStub.resolves(new Response('{}', { status: 200 }));
      await getAccountGatewayUsageSearch({ limit: 10, startDate: 'x' });
      let url = new URL(fetchStub.lastCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/account/gateway-usage/search');
      expect(url.searchParams.get('include_total')).to.equal('false');
      expect(url.searchParams.get('limit')).to.equal('10');
      expect(url.searchParams.get('start_date')).to.equal('x');

      fetchStub.resolves(new Response('{}', { status: 200 }));
      await getAccountGatewayUsageSearch({ includeTotal: true });
      url = new URL(fetchStub.lastCall.args[0], window.location.origin);
      expect(url.searchParams.has('include_total')).to.equal(false);
    });
  });

  describe('signOut', () => {
    const logoutCalls = () =>
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]) === '/api/v1/auth/logout');

    it('signs out on the server, clears tokens, navigates home, and hits /logout', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ redirect_url: null }), { status: 200 })
      );
      const navigate = sinon.stub();
      const assign = sinon.stub();
      const url = await signOut({ navigate, assign });

      expect(url).to.equal('/');
      expect(localStorage.getItem('accessToken')).to.equal(null);
      expect(localStorage.getItem('refreshToken')).to.equal(null);
      expect(navigate).to.have.been.calledWith('/');
      expect(assign).not.to.have.been.called;
      const [call] = logoutCalls();
      expect(call, 'expected POST /api/v1/auth/logout').to.exist;
      expect(call.args[1].method).to.equal('POST');
      expect(call.args[1].headers.Authorization).to.equal(
        'Bearer test-access-token'
      );
      const legacy = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]) === '/logout');
      expect(legacy, 'expected GET /logout').to.exist;
    });

    it('follows a same-origin redirect named by the server', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ redirect_url: '/next/page' }), {
          status: 200,
        })
      );
      const navigate = sinon.stub();
      const assign = sinon.stub();
      const url = await signOut({ navigate, assign });

      expect(url).to.equal('/next/page');
      expect(assign).to.have.been.calledOnceWith('/next/page');
      expect(navigate).not.to.have.been.called;
      expect(localStorage.getItem('accessToken')).to.equal(null);
    });

    for (const bad of [
      'https://evil.example/',
      '//evil.example',
      '/\\evil.example',
      'javascript:alert(1)',
      42,
    ]) {
      it(`ignores a server redirect of ${JSON.stringify(bad)}`, async () => {
        fetchStub.resolves(
          new Response(JSON.stringify({ redirect_url: bad }), { status: 200 })
        );
        const navigate = sinon.stub();
        const assign = sinon.stub();
        await signOut({ navigate, assign });
        expect(assign).not.to.have.been.called;
        expect(navigate).to.have.been.calledWith('/');
      });
    }

    it('still signs out locally when the server call fails', async () => {
      fetchStub.rejects(new TypeError('offline'));
      const navigate = sinon.stub();
      await signOut({ navigate, destination: '/login' });
      expect(localStorage.getItem('accessToken')).to.equal(null);
      expect(localStorage.getItem('refreshToken')).to.equal(null);
      expect(navigate).to.have.been.calledWith('/login');
    });

    it('does not throw when fetch returns a non-Promise', async () => {
      fetchStub.returns(undefined);
      const navigate = sinon.stub();
      await signOut({ navigate });
      expect(localStorage.getItem('accessToken')).to.equal(null);
      expect(navigate).to.have.been.calledWith('/');
    });

    it('skips the server when asked and when there is no token', async () => {
      fetchStub.resolves(new Response(null, { status: 204 }));
      await signOut({ navigate: sinon.stub(), serverSignOut: false });
      expect(logoutCalls()).to.have.length(0);

      localStorage.removeItem('accessToken');
      await signOut({ navigate: sinon.stub() });
      expect(logoutCalls()).to.have.length(0);
    });

    it('clears local state before the server answers', async () => {
      let answer: (r: Response) => void = () => {};
      fetchStub.callsFake((url: string) =>
        url === '/api/v1/auth/logout'
          ? new Promise<Response>((resolve) => {
              answer = resolve;
            })
          : Promise.resolve(new Response(null, { status: 204 }))
      );
      const navigate = sinon.stub();
      const done = signOut({ navigate });
      await Promise.resolve();
      expect(localStorage.getItem('accessToken')).to.equal(null);
      expect(localStorage.getItem('refreshToken')).to.equal(null);
      expect(navigate).not.to.have.been.called;
      answer(
        new Response(JSON.stringify({ redirect_url: null }), { status: 200 })
      );
      await done;
      expect(navigate).to.have.been.calledWith('/');
    });

    it('dispatches auth-change', async () => {
      fetchStub.resolves(new Response(null, { status: 204 }));
      const listener = sinon.stub();
      window.addEventListener('auth-change', listener);
      try {
        await signOut({ navigate: sinon.stub() });
      } finally {
        window.removeEventListener('auth-change', listener);
      }
      expect(listener).to.have.been.called;
    });
  });

  describe('isSameOriginPath', () => {
    it('accepts paths on this origin only', () => {
      expect(isSameOriginPath('/')).to.equal(true);
      expect(isSameOriginPath('/a/b?c=1#d')).to.equal(true);
      expect(isSameOriginPath('//x')).to.equal(false);
      expect(isSameOriginPath('/\\x')).to.equal(false);
      expect(isSameOriginPath('/a\nb')).to.equal(false);
      expect(isSameOriginPath('http://x/')).to.equal(false);
      expect(isSameOriginPath(null)).to.equal(false);
    });
  });

  describe('fetchWithAuth', () => {
    it('does not navigate on a late refusal of a cancelled server list', async () => {
      const controller = new AbortController();
      fetchStub.callsFake(async () => {
        controller.abort();
        return Response.json(
          { detail: { code: 'strong_sign_in_required', enroll_only: true } },
          { status: 403 }
        );
      });
      await getMCPServers({
        cache: 'no-store',
        passive: true,
        signal: controller.signal,
      }).catch(() => undefined);
      expect(fetchStub).to.have.been.calledOnce;
      expect(fetchStub.firstCall.args[1].signal).to.equal(controller.signal);
      expect(routerGoStub.callCount).to.equal(0);
    });

    it('includes Authorization header with access token', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      await fetchWithAuth('/api/v1/test');

      expect(fetchStub).to.have.been.calledOnce;
      const [url, options] = fetchStub.firstCall.args;
      expect(url).to.equal('/api/v1/test');
      expect(options?.headers).to.be.instanceOf(Headers);
      expect((options?.headers as Headers).get('Authorization')).to.equal(
        'Bearer test-access-token'
      );
    });

    it('redirects to login when no access token', async () => {
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');

      let threw = false;
      try {
        await fetchWithAuth('/api/v1/test');
      } catch (e: unknown) {
        threw = true;
        expect((e as Error).message).to.include('Not authenticated');
      }
      expect(threw).to.be.true;
      expect(routerGoStub).to.have.been.calledWith('/login');
    });

    it('never sends review controls to fetch or replays a guarded submission', async () => {
      fetchStub.callsFake(async () =>
        Response.json({ detail: { code: 'step_up_required' } }, { status: 401 })
      );
      const result = await fetchWithAuth('/api/v1/test', {
        method: 'POST',
        isCurrent: () => true,
        retryAuth: false,
        verifySession: async () => true,
        passive: false,
      });
      expect(result.status).to.equal(401);
      expect(fetchStub.callCount).to.equal(1);
      const init = fetchStub.firstCall.args[1];
      for (const key of [
        'passive',
        'retryAuth',
        'isCurrent',
        'verifySession',
      ]) {
        expect(init).not.to.have.property(key);
      }
    });

    it('does not refresh an obsolete scoped read', async () => {
      let current = true;
      fetchStub.callsFake(async () => {
        current = false;
        return Response.json({}, { status: 401 });
      });
      const result = await fetchWithAuth('/api/v1/test', {
        isCurrent: () => current,
      });
      expect(result.status).to.equal(401);
      expect(fetchStub.callCount).to.equal(1);
    });

    for (const action of ['logout', 'switch']) {
      it(`ignores a successful older renewal after a ${action}`, async () => {
        fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
        fetchStub.onSecondCall().callsFake(async () => {
          localStorage.clear();
          if (action === 'switch') {
            localStorage.setItem('accessToken', 'other');
            localStorage.setItem('refreshToken', 'other-refresh');
          }
          return Response.json({
            access_token: 'late',
            refresh_token: 'late-refresh',
          });
        });
        fetchStub.onThirdCall().resolves(Response.json({}));
        const result = await fetchWithAuth('/api/v1/test');
        expect(localStorage.getItem('accessToken')).to.equal(
          action === 'switch' ? 'other' : null
        );
        expect(localStorage.getItem('refreshToken')).to.equal(
          action === 'switch' ? 'other-refresh' : null
        );
        expect(fetchStub.callCount).to.equal(2);
        expect(result.status).to.equal(401);
      });
    }

    function token(sub: string, account_id: string, version: number): string {
      return 'x.' + btoa(JSON.stringify({ sub, account_id, version })) + '.x';
    }

    for (const change of [
      'account',
      'principal',
      'opaque',
      'revoked',
      'late',
      'same',
    ]) {
      it(`rechecks a concurrent renewal before replay: ${change}`, async () => {
        localStorage.setItem('accessToken', token('one', 'first', 1));
        const next =
          change === 'opaque'
            ? 'unknown'
            : token(
                change === 'principal' ? 'two' : 'one',
                change === 'account' ? 'second' : 'first',
                2
              );
        fetchStub.onFirstCall().callsFake(async () => {
          localStorage.setItem('accessToken', next);
          return Response.json({}, { status: 401 });
        });
        fetchStub.onSecondCall().resolves(Response.json({}));
        const verifySession = sinon.spy(async () => {
          if (change === 'late') localStorage.clear();
          return change !== 'revoked';
        });
        const response = await fetchWithAuth('/api/v1/test', { verifySession });
        expect(response.status).to.equal(change === 'same' ? 200 : 401);
        expect(fetchStub.callCount).to.equal(change === 'same' ? 2 : 1);
        expect(verifySession.calledOnce).to.equal(
          ['same', 'revoked', 'late'].includes(change)
        );
      });
    }

    for (const change of [
      'account',
      'principal',
      'opaque',
      'clear',
      'guarded',
      'same',
    ]) {
      it(`checks a write before replay: ${change}`, async () => {
        localStorage.setItem('accessToken', token('one', 'first', 1));
        const next =
          change === 'opaque'
            ? 'unknown'
            : token(
                change === 'principal' ? 'two' : 'one',
                change === 'account' ? 'second' : 'first',
                2
              );
        fetchStub.onFirstCall().callsFake(async () => {
          if (change === 'clear') localStorage.clear();
          else localStorage.setItem('accessToken', next);
          return Response.json({}, { status: 401 });
        });
        fetchStub.onSecondCall().resolves(Response.json({}));
        const response = await fetchWithAuth('/api/v1/test', {
          method: 'PUT',
          isCurrent: change === 'guarded' ? () => true : undefined,
        });
        expect(response.status).to.equal(change === 'same' ? 200 : 401);
        expect(fetchStub.callCount).to.equal(change === 'same' ? 2 : 1);
        if (change === 'same')
          expect(
            fetchStub.secondCall.args[1].headers.get('Authorization')
          ).to.equal('Bearer ' + next);
      });
    }

    it('separates pending reads across an account change before the storage signal', async () => {
      const first = token('one', 'first', 1);
      const next = token('one', 'second', 2);
      localStorage.setItem('accessToken', first);
      fetchStub.onFirstCall().resolves(Response.json('first'));
      fetchStub.onSecondCall().resolves(Response.json('second'));
      const original = fetchWithAuth('/api/v1/test');
      localStorage.setItem('accessToken', next);
      const replacement = fetchWithAuth('/api/v1/test');
      expect(await (await original).json()).to.equal('first');
      expect(await (await replacement).json()).to.equal('second');
    });

    it('refuses a replay after refresh returns another account for the same subject', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
      fetchStub.onSecondCall().resolves(
        Response.json({
          access_token: token('one', 'second', 2),
          refresh_token: 'renewed',
        })
      );
      const reset = sinon.spy();
      const off = onApiCachesInvalidated(reset);
      const verifySession = sinon.spy(async () => true);
      try {
        const response = await fetchWithAuth('/api/v1/test', {
          method: 'PUT',
          verifySession,
        });
        expect(response.status).to.equal(401);
        expect(fetchStub.callCount).to.equal(2);
        expect(verifySession.called).to.be.false;
        expect(reset.callCount).to.equal(1);
        expect(reset.firstCall.args[0]).to.be.undefined;
      } finally {
        off();
      }
    });

    it('keeps a no-replay read separate from a renewable read', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub.callsFake(async (url: string, init: RequestInit) => {
        if (url.endsWith('/auth/refresh'))
          return Response.json({
            access_token: token('one', 'first', 2),
            refresh_token: 'renewed',
          });
        const same =
          new Headers(init.headers).get('Authorization') ===
          'Bearer ' + token('one', 'first', 2);
        return Response.json({}, { status: same ? 200 : 401 });
      });
      const [ordinary, guarded] = await Promise.all([
        fetchWithAuth('/api/v1/test'),
        fetchWithAuth('/api/v1/test', { retryAuth: false }),
      ]);
      expect(ordinary.status).to.equal(200);
      expect(guarded.status).to.equal(401);
    });

    it('separates pending profiles before the storage signal', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      let finish!: (response: Response) => void;
      fetchStub
        .onFirstCall()
        .returns(new Promise<Response>((resolve) => (finish = resolve)));
      fetchStub.onSecondCall().resolves(Response.json({ id: 'two' }));
      const original = getUserProfile();
      localStorage.setItem('accessToken', token('two', 'first', 1));
      const replacement = getUserProfile();
      finish(Response.json({ id: 'one' }));
      expect((await replacement).id).to.equal('two');
      expect((await original).id).to.equal('one');
      expect((await getUserProfile()).id).to.equal('two');
      expect(fetchStub.callCount).to.equal(2);
    });

    for (const status of [403, 502]) {
      it(`ignores a stale refresh status ${status} after just the access token changes`, async () => {
        localStorage.setItem('accessToken', token('one', 'first', 1));
        const other = token('two', 'first', 1);
        fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
        fetchStub.onSecondCall().callsFake(async () => {
          localStorage.setItem('accessToken', other);
          return Response.json({}, { status });
        });
        expect((await fetchWithAuth('/api/v1/test')).status).to.equal(401);
        expect(fetchStub.callCount).to.equal(2);
        expect(localStorage.getItem('accessToken')).to.equal(other);
        expect(routerGoStub.called).to.be.false;
      });
    }

    it('rechecks the renewed token after synchronous auth listeners run', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
      fetchStub.onSecondCall().resolves(
        Response.json({
          access_token: token('one', 'first', 2),
          refresh_token: 'renewed',
        })
      );
      fetchStub.onThirdCall().resolves(Response.json({}));
      const off = onApiCachesInvalidated(() => localStorage.clear());
      try {
        expect(
          (await fetchWithAuth('/api/v1/test', { method: 'PUT' })).status
        ).to.equal(401);
        expect(fetchStub.callCount).to.equal(2);
      } finally {
        off();
      }
    });

    it('does not renew with a replaced refresh token before the storage signal', async () => {
      fetchStub.onFirstCall().callsFake(async () => {
        localStorage.setItem('refreshToken', 'other');
        return Response.json({}, { status: 401 });
      });
      fetchStub.onSecondCall().resolves(Response.json({}, { status: 429 }));
      const response = await fetchWithAuth('/api/v1/test', { method: 'PUT' });
      expect(response.status).to.equal(401);
      expect(fetchStub.callCount).to.equal(1);
    });

    it('rechecks a cached profile and boot account before the storage signal', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub
        .onFirstCall()
        .resolves(Response.json({ id: 'one', account_id: 'first' }));
      fetchStub.onSecondCall().resolves(Response.json({ id: 'second' }));
      fetchStub.onThirdCall().resolves(Response.json({ id: 'two' }));
      const profile = await getUserProfile();
      shareBootAccount(profile, { id: 'first' } as AccountOrganization);
      localStorage.setItem('accessToken', token('one', 'second', 1));
      expect((await getAccountDetails()).id).to.equal('second');
      expect((await getUserProfile()).id).to.equal('two');
    });

    it('separates pending refreshes across members before the storage signal', async () => {
      const first = token('one', 'first', 1);
      const next = token('two', 'first', 1);
      const renewed = token('two', 'first', 2);
      localStorage.setItem('accessToken', first);
      let finish!: (response: Response) => void;
      let refreshes = 0;
      fetchStub.callsFake(async (url: string, init: RequestInit) => {
        if (url.endsWith('/auth/refresh')) {
          if (++refreshes === 1)
            return new Promise<Response>((resolve) => (finish = resolve));
          return Response.json({
            access_token: renewed,
            refresh_token: 'next',
          });
        }
        const ok =
          new Headers(init.headers).get('Authorization') ===
          'Bearer ' + renewed;
        return Response.json({}, { status: ok ? 200 : 401 });
      });
      const original = fetchWithAuth('/api/v1/test');
      await waitUntil(() => refreshes === 1);
      localStorage.setItem('accessToken', next);
      localStorage.setItem('refreshToken', 'second');
      const replacement = fetchWithAuth('/api/v1/test');
      try {
        await waitUntil(() => refreshes === 2);
      } finally {
        finish(Response.json({}, { status: 403 }));
      }
      expect((await original).status).to.equal(401);
      expect((await replacement).status).to.equal(200);
      expect(fetchStub.callCount).to.equal(5);
    });

    it('does not join an authenticated read after storage is cleared', async () => {
      fetchStub.onFirstCall().resolves(Response.json('first'));
      const original = fetchWithAuth('/api/v1/test');
      localStorage.clear();
      const result = await fetchWithAuth('/api/v1/test').catch(
        (error: Error) => error
      );
      expect(result).to.be.instanceOf(Error);
      expect(routerGoStub.calledOnceWith('/login')).to.be.true;
      expect(await (await original).json()).to.equal('first');
      expect(fetchStub.calledOnce).to.be.true;
    });

    it('retains the subject check when both tokens omit the account claim', async () => {
      const subjectOnly = (version: number): string =>
        'x.' + btoa(JSON.stringify({ sub: 'one', version })) + '.x';
      localStorage.setItem('accessToken', subjectOnly(1));
      fetchStub.onFirstCall().callsFake(async () => {
        localStorage.setItem('accessToken', subjectOnly(2));
        return Response.json({}, { status: 401 });
      });
      fetchStub.onSecondCall().resolves(Response.json({}));
      expect((await fetchWithAuth('/api/v1/test')).status).to.equal(200);
      expect(fetchStub.callCount).to.equal(2);
    });

    it('honors enrollment after a recognized refresh', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
      fetchStub.onSecondCall().resolves(
        Response.json({
          access_token: token('one', 'first', 2),
          refresh_token: 'renewed',
        })
      );
      fetchStub
        .onThirdCall()
        .resolves(
          Response.json(
            { detail: { code: 'strong_sign_in_required', enroll_only: true } },
            { status: 403 }
          )
        );
      expect((await fetchWithAuth('/api/v1/test')).status).to.equal(403);
      expect(routerGoStub.calledOnceWith('/enroll-sign-in')).to.be.true;
    });

    it('does not refresh an upstream rejection or an expired challenge', async () => {
      for (const body of [
        { error: { message: 'Rejected' } },
        { detail: { code: 'challenge_expired' } },
      ]) {
        fetchStub.resetHistory();
        fetchStub.callsFake(async () => Response.json(body, { status: 401 }));
        const response = await fetchWithAuth('/api/v1/test');
        expect(response.status).to.equal(401);
        expect(fetchStub.calledOnce).to.be.true;
      }
    });

    it('signals one renewal only for the same membership and handles storage clear', () => {
      const reset = sinon.spy();
      const off = onApiCachesInvalidated(reset);
      try {
        const previous = token('one', 'first', 1);
        for (const [next, reason] of [
          [token('one', 'first', 2), 'refresh'],
          [token('two', 'first', 2), undefined],
          [token('one', 'second', 2), undefined],
          [null, undefined],
        ] as const) {
          reset.resetHistory();
          window.dispatchEvent(
            new StorageEvent('storage', {
              key: next === null ? null : 'accessToken',
              oldValue: next === null ? null : previous,
              newValue: next,
            })
          );
          expect(reset.callCount).to.equal(1);
          expect(reset.firstCall.args[0]).to.equal(reason);
        }
      } finally {
        off();
      }
    });

    it('sends one cache reset when signing out', async () => {
      const reset = sinon.spy();
      const off = onApiCachesInvalidated(reset);
      try {
        await signOut({ serverSignOut: false, navigate: () => {} });
        expect(reset.callCount).to.equal(1);
        expect(reset.firstCall.args[0]).to.be.undefined;
      } finally {
        off();
      }
    });

    it('retains the refresh reason through same-member renewal on a normal read', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
      fetchStub.onSecondCall().resolves(
        Response.json({
          access_token: token('one', 'first', 2),
          refresh_token: 'new-refresh',
        })
      );
      fetchStub.onThirdCall().resolves(Response.json({}));
      const reset = sinon.spy();
      const off = onApiCachesInvalidated(reset);
      try {
        const response = await fetchWithAuth('/api/v1/test');
        expect(response.status).to.equal(200);
        expect(fetchStub.callCount).to.equal(3);
        expect(reset.callCount).to.equal(1);
        expect(reset.firstCall.args[0]).to.equal('refresh');
      } finally {
        off();
      }
    });

    it('refreshes token and retries on 401', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      const renewed = token('one', 'first', 2);
      const successResponse = new Response(JSON.stringify({ data: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

      let callCount = 0;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        callCount++;
        const url = typeof input === 'string' ? input : input.toString();
        if (callCount === 1) {
          return new Response(JSON.stringify({}), {
            status: 401,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/auth/refresh')) {
          return new Response(
            JSON.stringify({
              access_token: renewed,
              refresh_token: 'new-refresh-token',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return successResponse;
      });

      const response = await fetchWithAuth('/api/v1/test');

      expect(response?.status).to.equal(200);
      expect(fetchStub).to.have.been.calledThrice; // initial 401, refresh, retry
      const refreshCall = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).includes('/api/v1/auth/refresh'));
      expect(refreshCall).to.exist;
      const retryCall = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]) === '/api/v1/test' &&
            (c.args[1] as RequestInit)?.headers &&
            (c.args[1] as RequestInit).headers instanceof Headers &&
            ((c.args[1] as RequestInit).headers as Headers).get(
              'Authorization'
            ) ===
              'Bearer ' + renewed
        );
      expect(retryCall).to.exist;
    });

    it('redirects to login when refresh fails on 401', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          return new Response(
            JSON.stringify({ detail: 'Invalid refresh token' }),
            { status: 401, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      let threw = false;
      try {
        await fetchWithAuth('/api/v1/test');
      } catch (e: unknown) {
        threw = true;
        expect((e as Error).message).to.include(
          'Failed to refresh token, redirecting to login.'
        );
      }
      expect(threw).to.be.true;
      expect(routerGoStub).to.have.been.calledWith('/login');
    });

    // protects=a sign-out caused by an administrator's policy change carries
    // its reason to the sign-in page; fails_when=reason header is dropped;
    // no_claim=server is stubbed.
    it('keeps the session end reason for the sign-in page', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          return new Response(JSON.stringify({ detail: 'Session revoked' }), {
            status: 401,
            headers: {
              'Content-Type': 'application/json',
              'X-Session-End-Reason': 'sign_in_policy',
            },
          });
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      await fetchWithAuth('/api/v1/test').catch(() => undefined);
      const { takeSessionEndNotice } =
        await import('./services/session-end-notice');
      expect(takeSessionEndNotice()).to.contain(
        'requires a second sign-in step'
      );
    });

    it('clears tokens when refresh is definitively rejected', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          return new Response(
            JSON.stringify({ detail: 'Invalid refresh token' }),
            { status: 401, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      try {
        await fetchWithAuth('/api/v1/test');
      } catch {
        // expected
      }
      expect(localStorage.getItem('accessToken')).to.be.null;
      expect(localStorage.getItem('refreshToken')).to.be.null;
    });

    // protects=a sign-in that lands while an old session's refresh is being
    // refused (another tab, re-login) survives; fails_when=the stale
    // rejection wipes the new pair; no_claim=server is stubbed.
    it('keeps a newer session stored while a stale refresh was refused', async () => {
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          // A fresh sign-in stores a new pair while this refresh is in flight.
          localStorage.setItem('accessToken', 'fresh-access-token');
          localStorage.setItem('refreshToken', 'fresh-refresh-token');
          return new Response(
            JSON.stringify({ detail: 'Invalid refresh token' }),
            { status: 401, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      await fetchWithAuth('/api/v1/test').catch(() => undefined);
      expect(localStorage.getItem('accessToken')).to.equal(
        'fresh-access-token'
      );
      expect(localStorage.getItem('refreshToken')).to.equal(
        'fresh-refresh-token'
      );
      expect(routerGoStub).not.to.have.been.calledWith('/login');
    });

    it('keeps session and retries twice when refresh fails transiently', async () => {
      let refreshCalls = 0;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          refreshCalls++;
          // Simulate a deploy blip: both refresh attempts return 502.
          return new Response('Bad Gateway', { status: 502 });
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const response = await fetchWithAuth('/api/v1/test');

      // Transient failure: original 401 response is returned, session intact.
      expect(response.status).to.equal(401);
      expect(refreshCalls).to.equal(3); // initial attempt + two retries
      expect(localStorage.getItem('accessToken')).to.equal('test-access-token');
      expect(localStorage.getItem('refreshToken')).to.equal(
        'test-refresh-token'
      );
      expect(routerGoStub).to.not.have.been.calledWith('/login');
    });

    it('recovers when the transient retry succeeds', async () => {
      localStorage.setItem('accessToken', token('one', 'first', 1));
      const renewed = token('one', 'first', 2);
      let refreshCalls = 0;
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/auth/refresh')) {
          refreshCalls++;
          if (refreshCalls === 1) {
            return new Response('Bad Gateway', { status: 502 });
          }
          return new Response(
            JSON.stringify({
              access_token: renewed,
              refresh_token: 'recovered-refresh-token',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        const headers =
          (fetchStub.lastCall?.args[1] as RequestInit | undefined)?.headers ??
          null;
        const auth =
          headers instanceof Headers ? headers.get('Authorization') : null;
        if (auth === 'Bearer ' + renewed) {
          return new Response(JSON.stringify({ data: 'ok' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({}), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const response = await fetchWithAuth('/api/v1/test');

      expect(response.status).to.equal(200);
      expect(refreshCalls).to.equal(2);
      expect(localStorage.getItem('accessToken')).to.equal(renewed);
      expect(localStorage.getItem('refreshToken')).to.equal(
        'recovered-refresh-token'
      );
    });

    it('asks once when two callers want the same GET at the same time', async () => {
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(async () => {
        await gate;
        return new Response(JSON.stringify({ users: [{ id: 'user-1' }] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const both = Promise.all([
        fetchWithAuth('/api/v1/users?skip=0&limit=100'),
        fetchWithAuth('/api/v1/users?skip=0&limit=100'),
      ]);
      release();
      const [first, second] = await both;

      expect(fetchStub.callCount, 'one network request').to.equal(1);
      // Each caller reads its own body: a shared response consumed once
      // would leave the second caller with a locked stream.
      expect(await first.json()).to.eql({ users: [{ id: 'user-1' }] });
      expect(await second.json()).to.eql({ users: [{ id: 'user-1' }] });
    });

    it('asks again once the shared request has settled', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      await fetchWithAuth('/api/v1/features');
      await fetchWithAuth('/api/v1/features');

      // A coalescer, not a cache: nothing is remembered after a response
      // lands, so nobody can read a stale body.
      expect(fetchStub.callCount).to.equal(2);
    });

    it('does not join a GET that was in flight when caches were invalidated', async () => {
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(async () => {
        await gate;
        return new Response('stale', { status: 404 });
      });

      const first = fetchWithAuth('/api/v1/users?skip=0&limit=100');
      invalidateApiCaches();
      fetchStub.callsFake(async () => {
        return new Response(JSON.stringify({ users: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      const second = fetchWithAuth('/api/v1/users?skip=0&limit=100');
      release();
      const [stale, fresh] = await Promise.all([first, second]);

      expect(stale.status).to.equal(404);
      expect(fresh.status).to.equal(200);
      expect(await fresh.json()).to.eql({ users: [] });
    });

    it('does not let a read after a write join a read from before it', async () => {
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      let reads = 0;
      fetchStub.callsFake(
        async (_input: RequestInfo | URL, init?: RequestInit) => {
          if ((init?.method || 'GET') !== 'GET') {
            return new Response('{}', { status: 200 });
          }
          reads += 1;
          const answer = reads === 1 ? 'before' : 'after';
          if (reads === 1) await gate;
          return new Response(JSON.stringify({ answer }), { status: 200 });
        }
      );

      const before = fetchWithAuth('/api/v1/teams?skip=0&limit=100');
      await fetchWithAuth('/api/v1/teams', { method: 'POST', body: '{}' });
      const after = fetchWithAuth('/api/v1/teams?skip=0&limit=100');
      release();

      expect(await (await before).json()).to.eql({ answer: 'before' });
      expect(await (await after).json()).to.eql({ answer: 'after' });
    });

    it('never joins two writes to the same URL', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      await Promise.all([
        fetchWithAuth('/api/v1/flows', { method: 'POST', body: '{}' }),
        fetchWithAuth('/api/v1/flows', { method: 'POST', body: '{}' }),
      ]);

      expect(fetchStub.callCount).to.equal(2);
    });
  });

  describe('passive requests (the paywall is a user action)', () => {
    const upgradeRequired = () =>
      new Response(
        JSON.stringify({
          detail: { code: 'upgrade_required', feature: 'price_overrides' },
        }),
        { status: 402, headers: { 'Content-Type': 'application/json' } }
      );

    /** Collect every upgrade dialog request raised while `run` runs. */
    async function modalEvents(run: () => Promise<unknown>) {
      const seen: CustomEvent[] = [];
      const listener = (event: Event) => seen.push(event as CustomEvent);
      window.addEventListener('show-upgrade-modal', listener);
      try {
        await run();
      } finally {
        window.removeEventListener('show-upgrade-modal', listener);
      }
      return seen;
    }

    it('still opens the dialog for a 402 nobody marked passive', async () => {
      // The founder decision narrows where the dialog appears, not whether a
      // click on a gated feature still explains itself.
      fetchStub.resolves(upgradeRequired());

      const seen = await modalEvents(() =>
        fetchWithAuth('/api/v1/billing/cost/pricing-overrides')
      );

      expect(seen).to.have.length(1);
      expect(seen[0].detail).to.eql({
        code: 'upgrade_required',
        feature: 'price_overrides',
      });
    });

    it('leaves a passive 402 to the caller, with no dialog', async () => {
      fetchStub.resolves(upgradeRequired());

      let status = 0;
      const seen = await modalEvents(async () => {
        const response = await fetchWithAuth(
          '/api/v1/billing/cost/pricing-overrides',
          { passive: true }
        );
        status = response.status;
      });

      expect(seen, 'no dialog from a background read').to.have.length(0);
      // The answer is still the answer: the caller decides what to render.
      expect(status).to.equal(402);
    });

    /** Collect every toast request raised while `run` runs. */
    async function toastEvents(run: () => Promise<unknown>) {
      const seen: CustomEvent[] = [];
      const listener = (event: Event) => seen.push(event as CustomEvent);
      window.addEventListener('show-toast', listener);
      try {
        await run();
      } finally {
        window.removeEventListener('show-toast', listener);
      }
      return seen;
    }

    it('never treats a rate limit as a paywall', async () => {
      // Core answers 429 for ordinary limits (test pushes per minute, notes
      // per hour). That is not an answer about the plan, so no upgrade
      // dialog, passive or not.
      fetchStub.callsFake(
        async () => new Response('{"detail":"slow down"}', { status: 429 })
      );

      const passiveSeen = await modalEvents(() =>
        fetchWithAuth('/api/v1/agents', { passive: true })
      );
      const activeSeen = await modalEvents(() =>
        fetchWithAuth('/api/v1/agents')
      );

      expect(passiveSeen).to.have.length(0);
      expect(activeSeen).to.have.length(0);
    });

    it("toasts the server's own rate-limit sentence to the reader who asked", async () => {
      fetchStub.callsFake(
        async () =>
          new Response(
            '{"detail":"Only 3 test notifications per minute. Try again shortly."}',
            { status: 429 }
          )
      );

      const passiveSeen = await toastEvents(() =>
        fetchWithAuth('/api/v1/agents', { passive: true })
      );
      let body: unknown;
      const activeSeen = await toastEvents(async () => {
        const response = await fetchWithAuth('/api/v1/agents');
        body = await response.json();
      });

      expect(passiveSeen, 'silent in the background').to.have.length(0);
      expect(activeSeen).to.have.length(1);
      expect(activeSeen[0].detail).to.eql({
        message: 'Only 3 test notifications per minute. Try again shortly.',
        variant: 'warning',
      });
      // The body is read from a clone: the caller still gets it.
      expect(body).to.eql({
        detail: 'Only 3 test notifications per minute. Try again shortly.',
      });
    });

    it('reads the sentence out of the {code, message} refusal shape', async () => {
      fetchStub.resolves(
        new Response(
          JSON.stringify({
            detail: { code: 'rate_limited', message: 'Queue is full.' },
          }),
          { status: 429 }
        )
      );
      const seen = await toastEvents(() => fetchWithAuth('/api/v1/agents'));
      expect(seen[0].detail.message).to.equal('Queue is full.');
    });

    it('falls back to Retry-After, then to a generic line', async () => {
      fetchStub.resolves(
        new Response('<html>Too Many Requests</html>', {
          status: 429,
          headers: { 'Retry-After': '30' },
        })
      );
      const withHeader = await toastEvents(() =>
        fetchWithAuth('/api/v1/agents')
      );
      expect(withHeader[0].detail.message).to.equal(
        'Too many requests. Try again in 30 seconds.'
      );

      fetchStub.resolves(new Response('', { status: 429 }));
      const bare = await toastEvents(() => fetchWithAuth('/api/v1/agents'));
      expect(bare[0].detail.message).to.equal(RATE_LIMIT_FALLBACK_MESSAGE);
    });

    it('never sends the flag to the server', async () => {
      fetchStub.resolves(
        new Response('{}', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      await fetchWithAuth('/api/v1/agents', { passive: true });

      const [, options] = fetchStub.firstCall.args;
      expect(options).to.not.have.property('passive');
    });

    it("keeps a passive read out of an active caller's coalesced request", async () => {
      // Sharing one in-flight GET would hand the active caller's answer to a
      // passive one, or worse, silence the dialog for the reader who clicked.
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(async () => {
        await gate;
        return upgradeRequired();
      });

      const seen = await modalEvents(async () => {
        const both = Promise.all([
          fetchWithAuth('/api/v1/billing/cost/pricing-overrides', {
            passive: true,
          }),
          fetchWithAuth('/api/v1/billing/cost/pricing-overrides'),
        ]);
        release();
        await both;
      });

      expect(fetchStub.callCount, 'two separate requests').to.equal(2);
      expect(seen, 'one dialog, for the caller who asked').to.have.length(1);
    });

    it('reads the usage nudges without ever interrupting the page', async () => {
      // The nudge banner loads itself on every console page, so it is the
      // definition of a request nobody asked for. A 429 there used to raise
      // the rate-limit dialog over whatever the reader was doing.
      fetchStub.resolves(
        new Response('{"detail":"slow down"}', { status: 429 })
      );

      let nudges: unknown;
      const seen = await modalEvents(async () => {
        nudges = await getUsageNudges();
      });

      expect(seen, 'no dialog from the banner').to.have.length(0);
      expect(nudges).to.eql(NO_USAGE_NUDGES);
      const [, options] = fetchStub.firstCall.args;
      expect(options).to.not.have.property('passive');
    });

    it('namespaces the passive key with printable characters only', () => {
      // An invisible separator (a NUL or any other control byte) works at
      // runtime and passes type checking, but it makes this file "binary" for
      // grep, ripgrep, git grep and editor search. Keep the separator
      // readable, and fail here if anyone retypes it as something invisible.
      const key = coalesceKey('/api/v1/billing/cost/pricing-overrides', true);

      expect(key).to.equal('passive|/api/v1/billing/cost/pricing-overrides');
      // eslint-disable-next-line no-control-regex
      expect(
        /[\x00-\x1f\x7f]/.test(key),
        `control byte in ${JSON.stringify(key)}`
      ).to.be.false;
      expect(key).to.match(/^[\x20-\x7e]+$/);
      // The active key is the bare URL, so a passive read can never take an
      // active caller's slot.
      expect(coalesceKey('/api/v1/agents')).to.equal('/api/v1/agents');
      expect(coalesceKey('/api/v1/agents', false)).to.equal('/api/v1/agents');
      expect(coalesceKey('/api/v1/agents', true)).to.not.equal(
        coalesceKey('/api/v1/agents')
      );
    });

    it('does not coalesce passive reads of two different gated features', async () => {
      // Two background legs of the same boot-time `Promise.allSettled` ask
      // about different features: one answer must never be handed to the
      // other, whatever the separator in the key is.
      fetchStub.callsFake(
        async (input: RequestInfo | URL) =>
          new Response(JSON.stringify({ url: String(input) }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
      );

      const [overrides, analytics] = await Promise.all([
        fetchWithAuth('/api/v1/billing/cost/pricing-overrides', {
          passive: true,
        }),
        fetchWithAuth('/api/v1/analytics/summary', { passive: true }),
      ]);

      expect(fetchStub.callCount, 'one request per feature').to.equal(2);
      expect(await overrides.json()).to.eql({
        url: '/api/v1/billing/cost/pricing-overrides',
      });
      expect(await analytics.json()).to.eql({
        url: '/api/v1/analytics/summary',
      });
      expect(
        coalesceKey('/api/v1/billing/cost/pricing-overrides', true)
      ).to.not.equal(coalesceKey('/api/v1/analytics/summary', true));
    });

    it('changes nothing where no plan gate exists (self-hosted default)', async () => {
      // Without the billing plugin there is no capability gate and no 402, so
      // a passive call is an ordinary call and returns the same body.
      fetchStub.resolves(
        new Response(JSON.stringify([{ id: 'override-1' }]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const seen = await modalEvents(async () => {
        const passive = await fetchWithAuth(
          '/api/v1/billing/cost/pricing-overrides',
          { passive: true }
        );
        expect(passive.status).to.equal(200);
        expect(await passive.json()).to.eql([{ id: 'override-1' }]);
      });

      expect(seen).to.have.length(0);
    });
  });

  describe('getFlowExecutions', () => {
    it('passes bounded filter params for lightweight list requests', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      await getFlowExecutions({
        limit: 21,
        skip: 20,
        flowId: 'flow-1',
        status: ['RUNNING', 'PENDING'],
      });

      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/flows/executions');
      expect(url.searchParams.get('limit')).to.equal('21');
      expect(url.searchParams.get('skip')).to.equal('20');
      expect(url.searchParams.get('flow_id')).to.equal('flow-1');
      expect(url.searchParams.getAll('status')).to.deep.equal([
        'RUNNING',
        'PENDING',
      ]);
    });
  });

  describe('getFlows', () => {
    const ok = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

    it('passes skip and limit for a paged list', async () => {
      fetchStub.resolves(ok([]));

      await getFlows({ skip: 100, limit: 100 });

      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.pathname).to.equal('/api/v1/flows');
      expect(url.searchParams.get('skip')).to.equal('100');
      expect(url.searchParams.get('limit')).to.equal('100');
    });

    it('throws when the list request fails', async () => {
      fetchStub.resolves(new Response('error', { status: 500 }));
      let message = '';
      try {
        await getFlows();
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Failed to fetch flows');
    });
  });

  describe('getAllFlows', () => {
    const ok = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

    it('pages until a short page', async () => {
      fetchStub.onCall(0).resolves(
        ok([
          { id: '1', name: 'A' },
          { id: '2', name: 'B' },
        ])
      );
      fetchStub.onCall(1).resolves(ok([{ id: '3', name: 'C' }]));

      const result = await getAllFlows({ pageSize: 2 });

      expect(result.truncated).to.be.false;
      expect(
        result.flows.map((flow: { name: string }) => flow.name)
      ).to.deep.equal(['A', 'B', 'C']);
      expect(fetchStub.callCount).to.equal(2);
      const first = new URL(
        fetchStub.firstCall.args[0],
        window.location.origin
      );
      const second = new URL(
        fetchStub.secondCall.args[0],
        window.location.origin
      );
      expect(first.searchParams.get('skip')).to.equal('0');
      expect(first.searchParams.get('limit')).to.equal('2');
      expect(second.searchParams.get('skip')).to.equal('2');
      expect(second.searchParams.get('limit')).to.equal('2');
    });

    it('does not treat a failed page as an empty account', async () => {
      fetchStub.resolves(new Response('error', { status: 500 }));
      let message = '';
      try {
        await getAllFlows({ pageSize: 2 });
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Failed to fetch flows');
    });

    it('stops at the page cap and reports truncated', async () => {
      let n = 0;
      fetchStub.callsFake(async () => {
        n += 1;
        return ok([{ id: String(n), name: 'A' }]);
      });

      const result = await getAllFlows({ pageSize: 1 });

      expect(result.truncated).to.be.true;
      expect(result.flows).to.have.lengthOf(FLOW_LIST_MAX_PAGES);
      expect(fetchStub.callCount).to.equal(FLOW_LIST_MAX_PAGES);
    });

    it('keeps one row when the same id appears on two pages', async () => {
      fetchStub.onCall(0).resolves(
        ok([
          { id: '1', name: 'A' },
          { id: '2', name: 'B' },
        ])
      );
      fetchStub.onCall(1).resolves(
        ok([
          { id: '2', name: 'B-renamed' },
          { id: '3', name: 'C' },
        ])
      );
      fetchStub.onCall(2).resolves(ok([]));

      const result = await getAllFlows({ pageSize: 2 });

      expect(result.truncated).to.be.false;
      expect(result.flows.map((flow: { id: string }) => flow.id)).to.deep.equal(
        ['1', '2', '3']
      );
      expect(
        result.flows.map((flow: { name: string }) => flow.name)
      ).to.deep.equal(['A', 'B', 'C']);
    });
  });

  describe('getAllFlowSummaries', () => {
    const ok = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

    it('pages /flows/summary without stats until a short page', async () => {
      fetchStub.onCall(0).resolves(
        ok([
          { id: '1', name: 'A' },
          { id: '2', name: 'B' },
        ])
      );
      fetchStub.onCall(1).resolves(ok([{ id: '3', name: 'C' }]));

      const result = await getAllFlowSummaries({ pageSize: 2 });

      expect(result.truncated).to.be.false;
      expect(result.flows.map((flow) => flow.name)).to.deep.equal([
        'A',
        'B',
        'C',
      ]);
      expect(fetchStub.callCount).to.equal(2);
      const [first, second] = [fetchStub.firstCall, fetchStub.secondCall].map(
        (call) => new URL(call.args[0], window.location.origin)
      );
      expect(first.pathname).to.equal('/api/v1/flows/summary');
      expect(first.searchParams.get('include_stats')).to.equal('false');
      expect(first.searchParams.get('skip')).to.equal('0');
      expect(first.searchParams.get('limit')).to.equal('2');
      expect(second.searchParams.get('skip')).to.equal('2');
    });

    it('asks for the server maximum by default', async () => {
      fetchStub.resolves(ok([]));
      await getAllFlowSummaries();
      const url = new URL(fetchStub.firstCall.args[0], window.location.origin);
      expect(url.searchParams.get('limit')).to.equal(
        String(FLOW_SUMMARY_PAGE_SIZE)
      );
    });

    it('does not treat a failed page as an empty account', async () => {
      fetchStub.resolves(new Response('error', { status: 500 }));
      let message = '';
      try {
        await getAllFlowSummaries({ pageSize: 2 });
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Failed to fetch flow summaries');
    });

    it('stops at the page cap and reports truncated', async () => {
      let n = 0;
      fetchStub.callsFake(async () => {
        n += 1;
        return ok([{ id: String(n), name: 'A' }]);
      });

      const result = await getAllFlowSummaries({ pageSize: 1 });

      expect(result.truncated).to.be.true;
      expect(result.flows).to.have.lengthOf(FLOW_LIST_MAX_PAGES);
    });

    it('keeps one row when the same id appears on two pages', async () => {
      fetchStub.onCall(0).resolves(
        ok([
          { id: '1', name: 'A' },
          { id: '2', name: 'B' },
        ])
      );
      fetchStub.onCall(1).resolves(
        ok([
          { id: '2', name: 'B-renamed' },
          { id: '3', name: 'C' },
        ])
      );
      fetchStub.onCall(2).resolves(ok([]));

      const result = await getAllFlowSummaries({ pageSize: 2 });

      expect(result.flows.map((flow) => flow.id)).to.deep.equal([
        '1',
        '2',
        '3',
      ]);
      expect(result.flows.map((flow) => flow.name)).to.deep.equal([
        'A',
        'B',
        'C',
      ]);
    });
  });

  describe('uniqueFlowsById', () => {
    it('keeps the first name when the same id repeats', () => {
      expect(
        uniqueFlowsById([
          { id: '1', name: 'A' },
          { id: '1', name: 'A-renamed' },
          { id: '2', name: 'B' },
        ])
      ).to.deep.equal([
        { id: '1', name: 'A' },
        { id: '2', name: 'B' },
      ]);
    });
  });

  describe('AuthedElement.fetchData', () => {
    it('returns parsed JSON on success', async () => {
      const testData = { id: '1', name: 'Test' };
      fetchStub.resolves(
        new Response(JSON.stringify(testData), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const el = document.createElement(
        'test-authed-element'
      ) as TestAuthedElement;
      document.body.appendChild(el);
      await el.updateComplete;

      const result = await el.fetchDataForTest('/api/v1/test');

      expect(result).to.deep.equal(testData);
      document.body.removeChild(el);
    });

    it('returns null on HTTP error', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ detail: 'Not found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const el = document.createElement(
        'test-authed-element'
      ) as TestAuthedElement;
      document.body.appendChild(el);
      await el.updateComplete;

      const result = await el.fetchDataForTest('/api/v1/test');

      expect(result).to.be.null;
      document.body.removeChild(el);
    });

    it('rethrows PermissionError on 403 so views can show a denied state', async () => {
      const { PermissionError } = await import('./permissions');
      fetchStub.resolves(
        new Response(
          JSON.stringify({
            detail: 'Insufficient permissions. Required: view_cost',
          }),
          {
            status: 403,
            headers: { 'Content-Type': 'application/json' },
          }
        )
      );

      const el = document.createElement(
        'test-authed-element'
      ) as TestAuthedElement;
      document.body.appendChild(el);
      await el.updateComplete;

      let thrown: unknown;
      try {
        await el.fetchDataForTest('/api/v1/test');
      } catch (error) {
        thrown = error;
      }

      expect(thrown).to.be.instanceOf(PermissionError);
      expect((thrown as InstanceType<typeof PermissionError>).status).to.equal(
        403
      );
      expect(
        (thrown as InstanceType<typeof PermissionError>).requiredPermission
      ).to.equal('view_cost');
      document.body.removeChild(el);
    });

    it('returns null when fetchWithAuth throws (e.g. auth failure)', async () => {
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');

      const el = document.createElement(
        'test-authed-element'
      ) as TestAuthedElement;
      document.body.appendChild(el);
      await el.updateComplete;

      const result = await el.fetchDataForTest('/api/v1/test');

      expect(result).to.be.null;
      document.body.removeChild(el);
    });
  });

  describe('uploadAvatar', () => {
    const file = new File(['avatar'], 'photo.png', { type: 'image/png' });

    it('uses the API detail string when present', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ detail: 'Not an image.' }), {
          status: 400,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      let message = '';
      try {
        await uploadAvatar(file);
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Not an image.');
    });

    it('explains a 413 HTML body as too large', async () => {
      fetchStub.resolves(
        new Response('<html>413 Request Entity Too Large</html>', {
          status: 413,
          headers: { 'Content-Type': 'text/html' },
        })
      );

      let message = '';
      try {
        await uploadAvatar(file);
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Image too large to upload.');
    });

    it('includes the HTTP status when the body is not JSON', async () => {
      fetchStub.resolves(
        new Response('<html>Bad Gateway</html>', {
          status: 502,
          headers: { 'Content-Type': 'text/html' },
        })
      );

      let message = '';
      try {
        await uploadAvatar(file);
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Failed to upload avatar (502)');
    });
  });

  describe('tracker connection helpers', () => {
    const errorResponse = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 400,
        headers: { 'Content-Type': 'application/json' },
      });

    const messageOf = async (call: Promise<unknown>) => {
      try {
        await call;
      } catch (e: unknown) {
        return (e as Error).message;
      }
      return '';
    };

    it('validateTrackerToken surfaces the FastAPI detail string', async () => {
      fetchStub.resolves(
        errorResponse({
          detail: 'Tracker is bound to an installation that no longer exists.',
        })
      );

      expect(
        await messageOf(validateTrackerToken('github', 'unchanged'))
      ).to.equal('Tracker is bound to an installation that no longer exists.');
    });

    it('validateTrackerToken falls back to message, then a generic error', async () => {
      fetchStub.resolves(errorResponse({ message: 'Custom message' }));
      expect(
        await messageOf(validateTrackerToken('github', 'unchanged'))
      ).to.equal('Custom message');

      fetchStub.resolves(errorResponse({}));
      expect(
        await messageOf(validateTrackerToken('github', 'unchanged'))
      ).to.equal('Failed to validate token');
    });

    it('listProjectsForOrg surfaces the FastAPI detail string', async () => {
      fetchStub.resolves(
        errorResponse({ detail: 'Tracker not found or access denied' })
      );

      expect(
        await messageOf(listProjectsForOrg('github', 'unchanged', '9001'))
      ).to.equal('Tracker not found or access denied');

      fetchStub.resolves(errorResponse({}));
      expect(
        await messageOf(listProjectsForOrg('github', 'unchanged', '9001'))
      ).to.equal('Failed to list projects for organization');
    });

    const okJson = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });

    it('validateTrackerToken sends Bitbucket auth type and connection details', async () => {
      fetchStub.resolves(okJson({ success: true, orgs: [] }));

      await validateTrackerToken(
        'bitbucket',
        'token-value',
        undefined,
        undefined,
        undefined,
        {
          authType: 'oauth_token',
          connectionDetails: { token_kind: 'access', username: 'bot' },
        }
      );

      const [, options] = fetchStub.firstCall.args;
      const body = JSON.parse(options.body);
      expect(body.tracker_type).to.equal('bitbucket');
      expect(body.auth_type).to.equal('oauth_token');
      expect(body.connection_details).to.deep.equal({
        token_kind: 'access',
        username: 'bot',
      });
    });

    it('validateTrackerToken merges extra details with the Jira username', async () => {
      fetchStub.resolves(okJson({ success: true, orgs: [] }));

      await validateTrackerToken(
        'jira',
        'token-value',
        'https://jira.example.com',
        'someone',
        undefined,
        { connectionDetails: { extra: 1 } }
      );

      const body = JSON.parse(fetchStub.firstCall.args[1].body);
      expect(body.connection_details).to.deep.equal({
        username: 'someone',
        extra: 1,
      });
      expect(body).to.not.have.property('auth_type');
    });

    it('validateTrackerToken does not write the token to the console', async () => {
      fetchStub.resolves(okJson({ success: true, orgs: [] }));
      const log = sinon.spy(console, 'log');
      const debug = sinon.spy(console, 'debug');
      try {
        await validateTrackerToken(
          'github',
          'secret-token-value',
          'https://tracker.example.com',
          'someone'
        );
        const dumped = [log, debug]
          .flatMap((spy) => spy.args)
          .flat()
          .map((part) => String(part))
          .join('\n');
        expect(dumped).to.not.contain('secret-token-value');
        expect(log.called).to.equal(false);
        expect(debug.called).to.equal(false);
      } finally {
        log.restore();
        debug.restore();
      }
    });

    it('listProjectsForOrg forwards Bitbucket options', async () => {
      fetchStub.resolves(okJson({ projects: [] }));

      await listProjectsForOrg(
        'bitbucket',
        'token-value',
        'ws-uuid',
        undefined,
        undefined,
        'tracker-1',
        {
          authType: 'api_token',
          connectionDetails: { email: 'reviewer@example.com' },
        }
      );

      const body = JSON.parse(fetchStub.firstCall.args[1].body);
      expect(body.tracker_id).to.equal('tracker-1');
      expect(body.auth_type).to.equal('api_token');
      expect(body.connection_details).to.deep.equal({
        email: 'reviewer@example.com',
      });
    });

    it('addTracker and updateTracker surface the backend detail', async () => {
      fetchStub.resolves(
        errorResponse({ detail: 'Bitbucket app passwords are not supported.' })
      );
      expect(
        await messageOf(addTracker({ tracker_type: 'bitbucket' }))
      ).to.equal('Bitbucket app passwords are not supported.');

      fetchStub.resolves(errorResponse({}));
      expect(await messageOf(updateTracker('t-1', {}))).to.equal(
        'Failed to update tracker'
      );
    });

    it('trackerErrorDetail prefers detail, then message, then the fallback', () => {
      expect(trackerErrorDetail({ detail: 'd', message: 'm' }, 'f')).to.equal(
        'd'
      );
      expect(trackerErrorDetail({ message: 'm' }, 'f')).to.equal('m');
      expect(trackerErrorDetail({ detail: [{ msg: 'x' }] }, 'f')).to.equal('f');
      expect(trackerErrorDetail({ detail: '' }, 'f')).to.equal('f');
      expect(trackerErrorDetail(null, 'f')).to.equal('f');
    });
  });
  describe('flow write refusals', () => {
    const refusal = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 422,
        headers: { 'Content-Type': 'application/json' },
      });

    const messageOf = async (call: Promise<unknown>) => {
      try {
        await call;
      } catch (e: unknown) {
        return (e as Error).message;
      }
      return '';
    };

    it('surfaces the detail string, which names the entry refused', async () => {
      fetchStub.resolves(
        refusal({
          detail:
            "callable_flows entry 'Child flow' does not name a flow in this account",
        })
      );

      expect(await messageOf(updateFlow('flow-1', {}))).to.equal(
        "callable_flows entry 'Child flow' does not name a flow in this account"
      );
    });

    it('flattens a field error list instead of printing [object Object]', async () => {
      fetchStub.resolves(
        refusal({
          detail: [
            {
              loc: ['body', 'callable_flows'],
              msg: "Value error, callable_flows has a duplicate entry for 'Child flow'",
              type: 'value_error',
            },
          ],
        })
      );

      const message = await messageOf(createFlow({}));
      expect(message).to.include("'Child flow'");
      expect(message).to.include('callable_flows');
      expect(message).to.not.include('object Object');
    });

    it('falls back when the body carries no reason', async () => {
      fetchStub.resolves(refusal({}));
      expect(await messageOf(createFlow({}))).to.equal('Failed to create flow');

      fetchStub.resolves(refusal({ detail: [] }));
      expect(await messageOf(updateFlow('flow-1', {}))).to.equal(
        'Failed to update flow'
      );
    });
  });
  describe('conditional flow writes', () => {
    it('sends the loaded revision as If-Match', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ id: 'flow-1', revision: 8 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json', ETag: '"8"' },
        })
      );
      const updated = await updateFlow(
        'flow-1',
        { description: 'Reviews pull requests' },
        { revision: 7 }
      );
      expect(updated.revision).to.equal(8);
      const init = fetchStub.lastCall.args[1] as RequestInit;
      const headers = new Headers(init.headers);
      expect(headers.get('If-Match')).to.equal('"7"');
      expect(init.method).to.equal('PUT');
    });

    it('stays unconditional without a revision', async () => {
      fetchStub.resolves(
        new Response(JSON.stringify({ id: 'flow-1' }), { status: 200 })
      );
      await updateFlow('flow-1', { is_enabled: false });
      const headers = new Headers(
        (fetchStub.lastCall.args[1] as RequestInit).headers
      );
      expect(headers.has('If-Match')).to.equal(false);
    });

    it('turns 412 into a conflict that names the current revision', async () => {
      fetchStub.resolves(
        new Response(
          JSON.stringify({
            detail: {
              code: 'flow_revision_mismatch',
              message: 'The flow changed since it was read.',
              current_revision: 9,
            },
          }),
          {
            status: 412,
            headers: { 'Content-Type': 'application/json', ETag: '"9"' },
          }
        )
      );
      let caught: unknown;
      try {
        await updateFlow('flow-1', { description: 'x' }, { revision: 7 });
      } catch (error) {
        caught = error;
      }
      expect(caught).to.be.instanceOf(FlowRevisionConflictError);
      expect((caught as FlowRevisionConflictError).currentRevision).to.equal(9);
      expect((caught as Error).message).to.include('nothing was saved');
      expect((caught as Error).message).to.include('Your edits are still');
    });
  });
  describe('price override write refusals', () => {
    const messageOf = async (call: Promise<unknown>) => {
      try {
        await call;
      } catch (e: unknown) {
        return (e as Error).message;
      }
      return '';
    };

    const refusal = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });

    it('delete surfaces the detail string, so a refusal says why', async () => {
      fetchStub.resolves(
        refusal(403, {
          detail: 'Only an account owner can remove a price override.',
        })
      );
      expect(await messageOf(deleteModelPriceOverride('override-1'))).to.equal(
        'Only an account owner can remove a price override.'
      );

      fetchStub.resolves(refusal(404, { detail: 'Price override not found' }));
      expect(await messageOf(deleteModelPriceOverride('override-1'))).to.equal(
        'Price override not found'
      );
    });

    it('update surfaces the detail string', async () => {
      fetchStub.resolves(
        refusal(422, { detail: 'effective_until must follow effective_from' })
      );
      expect(
        await messageOf(updateModelPriceOverride('override-1', {}))
      ).to.equal('effective_until must follow effective_from');
    });

    it('falls back when the refusal carries no reason', async () => {
      fetchStub.resolves(refusal(500, {}));
      expect(await messageOf(deleteModelPriceOverride('override-1'))).to.equal(
        'Failed to delete model price override'
      );
      fetchStub.resolves(refusal(500, {}));
      expect(
        await messageOf(updateModelPriceOverride('override-1', {}))
      ).to.equal('Failed to update model price override');
    });
  });

  describe('startCheckout', () => {
    /**
     * Every answer the server can give, and what the person who clicked sees.
     *
     * The console modal has no other source of words: whatever this function
     * resolves or throws is what appears on screen. A body it cannot read used
     * to become "Unexpected checkout response", which named neither the
     * problem nor a way out.
     */
    const answer = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });

    const messageOf = async (call: Promise<unknown>) => {
      try {
        await call;
      } catch (e: unknown) {
        return (e as Error).message;
      }
      return '';
    };

    it('resolves a refresh answer with the reason instead of throwing', async () => {
      fetchStub.resolves(
        answer({
          action: 'refresh',
          code: 'subscription_exists',
          message:
            'Your account already has a Pro subscription (status: active), so there is nothing to check out.',
        })
      );

      const outcome = await startCheckout('pro', 'month');

      expect(outcome?.action).to.equal('refresh');
      expect(outcome?.code).to.equal('subscription_exists');
      expect(outcome?.message).to.contain('already has a Pro subscription');
    });

    it('fills a speakable sentence when a refresh answer has no message', async () => {
      // Older EE returns bare {action: "refresh"}. The modal assigns
      // outcome.message to role=status; an empty string would render nothing.
      fetchStub.resolves(answer({ action: 'refresh' }));

      const outcome = await startCheckout('pro', 'month');

      expect(outcome?.action).to.equal('refresh');
      expect(outcome?.message).to.equal(
        'Your subscription is already up to date. Nothing was charged.'
      );
    });

    it('asks the billing views to re-read the summary on refresh', async () => {
      // The whole point of a refresh answer: the screen is stale, not the
      // account. Nothing reloads the summary unless this event is dispatched.
      fetchStub.resolves(
        answer({
          action: 'refresh',
          code: 'subscription_exists',
          message: 'Already subscribed.',
        })
      );
      let seen = 0;
      const listener = () => {
        seen += 1;
      };
      window.addEventListener(BILLING_SUBSCRIPTION_CHANGED, listener);

      try {
        await startCheckout('pro', 'month');
      } finally {
        window.removeEventListener(BILLING_SUBSCRIPTION_CHANGED, listener);
      }

      expect(seen).to.equal(1);
    });

    it('navigates and reports the outcome for a redirect', async () => {
      // A hash keeps the assignment inside this page: a real Stripe URL would
      // navigate the test runner away.
      fetchStub.resolves(
        answer({
          action: 'redirect',
          code: 'checkout_session_created',
          url: '#stripe-checkout',
          message: 'Opening secure checkout for Pro.',
        })
      );
      const originalHash = window.location.hash;

      try {
        const outcome = await startCheckout('pro', 'month');
        expect(outcome?.action).to.equal('redirect');
        expect(outcome?.message).to.equal('Opening secure checkout for Pro.');
        expect(window.location.hash).to.equal('#stripe-checkout');
      } finally {
        window.location.hash = originalHash;
      }
    });

    it('surfaces the server sentence for an action it cannot perform', async () => {
      fetchStub.resolves(
        answer({
          action: 'contact_sales',
          code: 'sales_contact_required',
          message: 'Enterprise is not sold through self-serve checkout.',
        })
      );

      expect(await messageOf(startCheckout('enterprise', 'month'))).to.equal(
        'Enterprise is not sold through self-serve checkout.'
      );
    });

    it('never falls back to an opaque phrase when the body says nothing', async () => {
      fetchStub.resolves(answer({}));

      const message = await messageOf(startCheckout('pro', 'month'));

      expect(message).to.not.contain('Unexpected checkout response');
      expect(message).to.contain('Checkout could not be started');
    });

    it('passes a deployment refusal through in the server words', async () => {
      // catalog_not_synced means the image shipped without a synced catalog.
      // Rewording it hides the one instruction an operator needs.
      fetchStub.resolves(
        answer(
          {
            detail: {
              code: 'catalog_not_synced',
              message:
                'Pro is not available for purchase yet. Ask an administrator to sync the plan catalog.',
            },
          },
          503
        )
      );

      expect(await messageOf(startCheckout('pro', 'month'))).to.equal(
        'Pro is not available for purchase yet. Ask an administrator to sync the plan catalog.'
      );
    });
  });

  describe('startAnonymousCheckout', () => {
    const answer = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });

    it('sends no Authorization header and never diverts to login', async () => {
      // The whole point of the Stripe-first path: the caller has no account
      // yet. Routing this through fetchWithAuth would read the missing token
      // as a dead session and send the visitor to /login, which is the detour
      // this flow removes.
      localStorage.removeItem('accessToken');
      localStorage.removeItem('refreshToken');
      fetchStub.resolves(
        answer({
          action: 'redirect',
          code: 'checkout_session_created',
          url: '#stripe-anon',
          message: 'Opening secure checkout for Pro.',
        })
      );
      const originalHash = window.location.hash;

      try {
        const outcome = await startAnonymousCheckout('pro', 'year');
        expect(outcome?.code).to.equal('checkout_session_created');
        expect(window.location.hash).to.equal('#stripe-anon');
        expect(routerGoStub.called, 'no redirect to login').to.equal(false);
        const [url, options] = fetchStub.firstCall.args;
        expect(String(url)).to.contain('/billing/create-checkout-session');
        const headers = new Headers((options as RequestInit)?.headers);
        expect(headers.get('Authorization')).to.equal(null);
        expect(
          JSON.parse(String((options as RequestInit)?.body))
        ).to.deep.equal({ plan_id: 'pro', interval: 'year', return_to: null });
      } finally {
        window.location.hash = originalHash;
      }
    });

    it('reports a refusal in the server words', async () => {
      localStorage.removeItem('accessToken');
      fetchStub.resolves(
        answer(
          {
            detail: {
              code: 'catalog_not_synced',
              message: 'Pro is not available for purchase yet.',
            },
          },
          503
        )
      );

      let message = '';
      try {
        await startAnonymousCheckout('pro', 'month');
      } catch (e: unknown) {
        message = (e as Error).message;
      }
      expect(message).to.equal('Pro is not available for purchase yet.');
    });
  });

  describe('plan choice', () => {
    beforeEach(() => {
      // The durable "no" is remembered per tab, which in a test file is per
      // module. Each case starts from a console that has not asked yet.
      invalidateApiCaches();
    });

    it('reads the decision the server made', async () => {
      fetchStub.resolves(
        new Response(
          JSON.stringify({ show: true, reason: 'eligible', trial_days: 14 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );

      const decision = await getPlanChoice();

      expect(decision.show).to.equal(true);
      expect(decision.reason).to.equal('eligible');
      expect(decision.trial_days).to.equal(14);
    });

    it('asks nothing of a console with no billing plugin', async () => {
      // OSS: the endpoint does not exist, so a 404 is a normal answer here,
      // not an error, and it means "there is no plan to choose".
      fetchStub.resolves(new Response('Not Found', { status: 404 }));

      const decision = await getPlanChoice();

      expect(decision.show).to.equal(false);
      expect(decision.reason).to.equal('unavailable');
    });

    it('asks passively, so the question never raises a dialog', async () => {
      // The shell asks this on load. A rate limit on a question nobody typed
      // must not put the paywall dialog over the page (#770's rule).
      fetchStub.resolves(
        new Response('{"detail":"slow down"}', { status: 429 })
      );
      const seen: CustomEvent[] = [];
      const listener = (event: Event) => seen.push(event as CustomEvent);
      window.addEventListener('show-upgrade-modal', listener);

      let decision;
      try {
        decision = await getPlanChoice();
      } finally {
        window.removeEventListener('show-upgrade-modal', listener);
      }

      expect(seen, 'no dialog from a background question').to.have.length(0);
      expect(decision.show).to.equal(false);
      const [, options] = fetchStub.firstCall.args;
      expect(options).to.not.have.property('passive');
    });

    it('asks again after an unreachable plugin, and only once after a no', async () => {
      // Two different kinds of "false". A 404 or a 500 is the plugin being
      // absent or broken, and the question has to heal itself when it comes
      // back. A reasoned refusal (a member who cannot buy, an account that
      // already subscribes) writes nothing down on the core profile, so
      // without this memo those people would re-ask on every route change
      // for the life of the account, to be told the same thing.
      fetchStub.resolves(new Response('boom', { status: 500 }));
      expect((await getPlanChoice()).reason).to.equal('unavailable');
      expect((await getPlanChoice()).reason).to.equal('unavailable');
      expect(fetchStub.callCount).to.equal(2);

      fetchStub.resolves(
        new Response(
          JSON.stringify({
            show: false,
            reason: 'not_billing_actor',
            trial_days: 14,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );
      expect((await getPlanChoice()).reason).to.equal('not_billing_actor');
      expect(fetchStub.callCount).to.equal(3);

      const again = await getPlanChoice();
      expect(again.reason).to.equal('not_billing_actor');
      expect(again.trial_days).to.equal(14);
      expect(fetchStub.callCount, 'answered from the memo').to.equal(3);
    });

    it('keeps asking while the answer is still yes', async () => {
      // An open question is not settled, so nothing is remembered: the screen
      // has to be able to appear on a later load.
      fetchStub.resolves(
        new Response(
          JSON.stringify({ show: true, reason: 'eligible', trial_days: 14 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );

      await getPlanChoice();
      await getPlanChoice();

      expect(fetchStub.callCount).to.equal(2);
    });

    it('forgets the answer when the session does', async () => {
      // Signing out and in as somebody else must not inherit the previous
      // person's settled question.
      fetchStub.resolves(
        new Response(
          JSON.stringify({
            show: false,
            reason: 'subscription_exists',
            trial_days: 14,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );
      await getPlanChoice();
      await getPlanChoice();
      expect(fetchStub.callCount).to.equal(1);

      invalidateApiCaches();
      await getPlanChoice();
      expect(fetchStub.callCount).to.equal(2);
    });

    it('posts the free choice and throws when the write is refused', async () => {
      fetchStub.resolves(
        new Response(
          JSON.stringify({ show: false, reason: 'answered', trial_days: 14 }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );
      await recordFreePlanChoice();
      const [url, options] = fetchStub.firstCall.args;
      expect(String(url)).to.contain('/api/v1/billing/plan-choice');
      expect(options.method).to.equal('POST');

      // A screen that came down over a write that did not happen would ask
      // again on the next load, which reads as a bug, so this one throws.
      fetchStub.resolves(new Response('nope', { status: 500 }));
      let message = '';
      try {
        await recordFreePlanChoice();
      } catch (e) {
        message = (e as Error).message;
      }
      expect(message).to.contain('Could not record your choice');
    });
  });

  describe('getUsageNudges', () => {
    /**
     * Chrome, not content. Every failure has to read as "no nudges", because
     * the OSS console's whole guarantee is that a missing billing plugin
     * changes nothing on screen, and a console page must never fail over a
     * banner it was only going to be helpful with.
     */
    function body(payload: unknown, status = 200): Response {
      return new Response(JSON.stringify(payload), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    it('reads the envelope: nudges, window and ladder', async () => {
      fetchStub.callsFake(async () =>
        body({
          nudges: [
            {
              key: 'max_agents',
              ratio: 0.67,
              used: 2,
              limit: 3,
              unit: 'agents',
              plan_id: 'free',
              unlocks_at_plan: 'pro',
            },
          ],
          analytics_window: {
            days: 90,
            unlocks_at_plan: 'team',
            unlocks_at_plan_name: 'Team',
          },
          threshold: 0.5,
          bands: [0.5, 0.8, 1.0],
        })
      );

      const payload = await getUsageNudges();

      expect(payload.nudges).to.have.length(1);
      expect(payload.nudges[0].key).to.equal('max_agents');
      expect(payload.analytics_window?.days).to.equal(90);
      expect(payload.analytics_window?.unlocks_at_plan_name).to.equal('Team');
      expect(payload.threshold).to.equal(0.5);
      expect(payload.bands).to.deep.equal([0.5, 0.8, 1.0]);
    });

    const nudgeCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/billing/nudges'))
        .length;

    it('does not ask an install without the billing plugin', async () => {
      for (const features of [{}, { billing: false }]) {
        invalidateApiCaches();
        fetchStub.callsFake(async () => body({ edition: 'oss', features }));
        expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
      }
      expect(nudgeCalls()).to.equal(0);

      invalidateApiCaches();
      fetchStub.callsFake(async (url) =>
        body(
          String(url).endsWith('/features')
            ? { edition: 'cloud', features: { billing: true } }
            : { nudges: [], threshold: 0.5 }
        )
      );
      expect((await getUsageNudges()).threshold).to.equal(0.5);
      expect(nudgeCalls()).to.equal(1);
    });

    it('answers with nothing on OSS, where the route does not exist', async () => {
      fetchStub.resolves(body({ detail: 'Not Found' }, 404));
      expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
    });

    it('answers with nothing when a server has no such method', async () => {
      fetchStub.resolves(body({ detail: 'Method Not Allowed' }, 405));
      expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
    });

    it('answers with nothing when the network is gone', async () => {
      fetchStub.rejects(new TypeError('Failed to fetch'));
      expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
    });

    it('answers with nothing when the body is not the contract', async () => {
      for (const response of [
        body('a string'),
        body(42),
        body(null),
        new Response('not json'),
      ]) {
        invalidateApiCaches();
        fetchStub.callsFake(async (url) =>
          String(url).endsWith('/features')
            ? body({ features: { billing: true } })
            : response
        );
        expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
      }
      expect(nudgeCalls()).to.equal(4);
    });

    it('drops envelope fields that are the wrong shape', async () => {
      fetchStub.callsFake(async () =>
        body({
          nudges: 'many',
          analytics_window: 90,
          threshold: 'half',
          bands: 3,
        })
      );
      expect(await getUsageNudges()).to.deep.equal(NO_USAGE_NUDGES);
    });

    it('still reads a server that answers with the list alone', async () => {
      // The shape this endpoint carried before the window and the ladder
      // joined it, so the order the two repositories deploy in cannot
      // silently empty the banner.
      fetchStub.callsFake(async () =>
        body([
          {
            key: 'max_agents',
            ratio: 0.9,
            used: 9,
            limit: 10,
            unit: 'agents',
            plan_id: 'free',
            unlocks_at_plan: 'pro',
          },
        ])
      );

      const payload = await getUsageNudges();

      expect(payload.nudges).to.have.length(1);
      expect(payload.analytics_window).to.equal(null);
      expect(payload.threshold).to.equal(null);
    });

    it('reuses one answer across console mounts for a minute (#1590)', async () => {
      const clock = sinon.useFakeTimers({ now: 0, toFake: ['Date'] });
      try {
        fetchStub.callsFake(async () => body({ nudges: [] }));

        await getUsageNudges();
        clock.tick(59_000);
        await getUsageNudges();
        expect(nudgeCalls()).to.equal(1);

        clock.tick(1_000);
        await getUsageNudges();
        expect(nudgeCalls()).to.equal(2);
      } finally {
        clock.restore();
      }
    });

    it('asks again after sign-out clears the shared caches', async () => {
      fetchStub.callsFake(async () => body({ nudges: [] }));

      await getUsageNudges();
      invalidateApiCaches();
      await getUsageNudges();

      expect(nudgeCalls()).to.equal(2);
    });

    it('drops an answer that arrives after the cache was cleared', async () => {
      let release: (response: Response) => void = () => undefined;
      fetchStub.callsFake((url) =>
        String(url).endsWith('/features')
          ? Promise.resolve(body({ features: { billing: true } }))
          : new Promise((resolve) => {
              release = resolve;
            })
      );

      const pending = getUsageNudges();
      await waitUntil(() => nudgeCalls() === 1);
      invalidateApiCaches();
      release(body({ nudges: [{ key: 'stale' }] }));
      await pending;

      fetchStub.callsFake(async () => body({ nudges: [] }));
      const next = await getUsageNudges();

      expect(next.nudges).to.deep.equal([]);
      expect(nudgeCalls()).to.equal(2);
    });

    it('asks again after a plan change', async () => {
      fetchStub.callsFake(async () => body({ nudges: [] }));

      await getUsageNudges();
      window.dispatchEvent(new CustomEvent(BILLING_SUBSCRIPTION_CHANGED));
      await getUsageNudges();

      expect(nudgeCalls()).to.equal(2);
    });
  });

  describe('a period outside the plan analytics window', () => {
    /**
     * The 403 the reporting endpoints answer with is a plan fact, not a
     * failure, and only the typed error lets a caller tell the two apart
     * (one is worth offering an upgrade for, the other is a bug report).
     */
    function refused(): Response {
      return new Response(
        JSON.stringify({
          detail: {
            code: HISTORY_UNAVAILABLE_CODE,
            available_from: '2026-03-18T00:00:00+00:00',
            message: "This period is outside your plan's analytics history.",
          },
        }),
        { status: 403, headers: { 'Content-Type': 'application/json' } }
      );
    }

    async function caught(promise: Promise<unknown>): Promise<unknown> {
      try {
        await promise;
        return null;
      } catch (error) {
        return error;
      }
    }

    it('is a typed refusal on the gateway usage summary', async () => {
      fetchStub.resolves(refused());

      const error = await caught(getAccountGatewayUsageSummary({}));

      expect(isHistoryUnavailable(error)).to.equal(true);
      expect((error as Error).message).to.equal(
        "This period is outside your plan's analytics history."
      );
      expect((error as { availableFrom: string }).availableFrom).to.equal(
        '2026-03-18T00:00:00+00:00'
      );
    });

    it('is a typed refusal on the cost summary and the session timeline', async () => {
      fetchStub.resolves(refused());
      expect(
        isHistoryUnavailable(await caught(getCostAnalyticsSummary({})))
      ).to.equal(true);

      fetchStub.resolves(refused());
      expect(
        isHistoryUnavailable(
          await caught(getAccountRuntimeSessionActivityTimeline('session-1'))
        )
      ).to.equal(true);
    });

    it('leaves a plain 403 as the generic failure it is', async () => {
      // A permission problem is not something to sell a plan for.
      fetchStub.resolves(
        new Response(JSON.stringify({ detail: 'Forbidden' }), {
          status: 403,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const error = await caught(getAccountGatewayUsageSummary({}));

      expect(isHistoryUnavailable(error)).to.equal(false);
      expect((error as Error).message).to.equal(
        'Failed to fetch account gateway usage summary'
      );
    });
  });
});
