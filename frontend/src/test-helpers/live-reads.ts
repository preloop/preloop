import { expect, fixture, html } from '@open-wc/testing';
import type { LitElement, TemplateResult } from 'lit';
import sinon from 'sinon';
import '../setup-tests';
import { invalidateApiCaches } from '../api';
import type { ConsoleReadCache } from '../console-read-cache';
import type { AIModelGatewayUsageSummaryResponse } from '../types';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import { endTestSession, startTestSession } from './console-session';
import type { ModelCount } from '../views/authed/model-data';
import '../components/console-header';
import '../components/preloop-session-observer';
import '../views/authed/agents-view';
import '../views/authed/attention-view';
import '../views/authed/flow-executions-view';
import '../views/authed/flow-view';
import '../views/authed/flows-view';
import '../views/authed/inbox-view';
import '../views/authed/sessions-collection';
import '../views/authed/settings/ai-model-detail-view';
import '../views/authed/settings/ai-models-view';

const READ_MS = 3_000;
const EVENT_MS = 200;
const MINUTES = 2;

interface Read {
  path: string;
  at: number;
  state: 'pending' | 'done' | 'aborted';
}

interface Page {
  name: string;
  modern: boolean;
  url: string;
  view: (cache: ConsoleReadCache) => TemplateResult;
  /** The page's own list, which the stream used to start over. */
  main: RegExp;
  /** The most reads of that list in one minute. Zero: it announces changes. */
  most: number;
  /** Totals or statistics, which live activity renews at most twice a minute. */
  totals?: RegExp[];
}

const session = (enabled: boolean, cache: ConsoleReadCache) => ({
  enabled,
  cache,
  permissions: null,
});

/** A page the router hands its address to before it is on the page. */
function entered(tag: string, params: Record<string, string>): TemplateResult {
  const element = document.createElement(tag) as any;
  element.onBeforeEnter({ params, search: '', pathname: location.pathname });
  return html`${element}`;
}

const pages: Page[] = [
  {
    name: 'Models',
    modern: true,
    url: '/console/models',
    view: () => html`<model-directory></model-directory>`,
    main: /\/ai-models\/directory(\?|$)/,
    most: 2,
  },
  {
    name: 'a model',
    modern: false,
    url: '/console/settings/ai-models/model',
    view: () => entered('ai-model-detail-view', { modelId: 'model' }),
    main: /\/ai-models\/model(\?|$)/,
    most: 2,
  },
  {
    name: 'Flows',
    modern: true,
    url: '/console/flows',
    view: (cache) =>
      html`<flows-view .consoleSession=${session(true, cache)}></flows-view>`,
    main: /\/flows\/summary(\?|$)/,
    most: 2,
  },
  {
    name: 'Flows',
    modern: false,
    url: '/console/flows',
    view: () => html`<flows-view></flows-view>`,
    main: /\/flows\/summary(\?|$)/,
    most: 2,
  },
  {
    name: 'a flow’s cases',
    modern: true,
    url: '/console/flows/flow',
    view: () => entered('flow-view', { flowId: 'flow' }),
    main: /\/flows\/executions\?.*part=page/,
    most: 10,
    totals: [/\/flows\/executions\?.*part=count/],
  },
  {
    name: 'Runs',
    modern: false,
    url: '/console/flows/executions',
    view: () => html`<flow-executions-view></flow-executions-view>`,
    main: /\/flows\/executions\b/,
    most: 10,
  },
  {
    name: 'Runs',
    modern: true,
    url: '/console/runs',
    view: (cache) =>
      html`<flow-executions-view
        .consoleSession=${session(true, cache)}
      ></flow-executions-view>`,
    main: /\/runs\/(groups|directory)/,
    most: 0,
  },
  {
    name: 'Sessions',
    modern: true,
    url: '/console/runtime-sessions',
    view: (cache) =>
      html`<sessions-collection
        .session=${session(true, cache)}
        .search=${''}
      ></sessions-collection>`,
    main: /\/sessions\/query$/,
    most: 0,
  },
  {
    name: 'Inbox',
    modern: true,
    url: '/console/inbox',
    view: () =>
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search: '' }}
      ></inbox-view>`,
    main: /\/console\/inbox(\?|$)/,
    most: 10,
  },
  {
    name: 'the top bar',
    modern: true,
    url: '/console/models',
    view: () =>
      html`<console-header
        new-frame
        .inboxScope=${'account'}
      ></console-header>`,
    main: /\/console\/inbox\/count(\?|$)/,
    most: 10,
  },
  {
    name: 'Attention',
    modern: false,
    url: '/console/attention',
    view: () => html`<attention-view></attention-view>`,
    main: /\/approval-requests\?.*status=pending/,
    most: 10,
    totals: [/\/account\/gateway-usage\/summary/],
  },
  {
    name: 'Agents',
    modern: true,
    url: '/console/agents',
    view: () => html`<agents-view></agents-view>`,
    main: /\/agents\/directory(?!.*count=true)/,
    most: 10,
    totals: [/discovery-summary/, /directory.*count=true/],
  },
  {
    name: 'Agents',
    modern: false,
    url: '/console/agents',
    view: () => html`<agents-view></agents-view>`,
    main: /\/agents(\?|$)/,
    most: 10,
  },
  {
    name: 'the session widget',
    modern: false,
    url: '/console/agents/agent',
    view: () =>
      html`<preloop-session-observer
        .scope=${'managed_agent'}
        .scopeId=${'agent'}
      ></preloop-session-observer>`,
    main: /\/agents\/agent(\?|$)/,
    most: 10,
  },
];

function answer(url: URL): unknown {
  const path = url.pathname.replace('/api/v1', '');
  if (path === '/auth/users/me')
    return { id: 'reader', account_id: 'account', permissions: null };
  if (path === '/features') return { features: {} };
  if (path === '/trackers') return [];
  if (
    path === '/ai-models/directory' &&
    url.searchParams.get('count_only') === 'true'
  )
    return {
      matched: 0,
      total: 0,
      unpriced: 0,
      health: {},
      providers: [],
      requests: 0,
      cost: null,
      prior_cost: null,
    } satisfies ModelCount;
  if (path === '/console/inbox/count')
    return {
      scope: 'account',
      count: 1,
      waiting: 1,
      by_kind: { approvals: 1 },
    };
  if (path === '/flows/flow')
    return {
      id: 'flow',
      name: 'Review',
      account_id: 'account',
      agent_config: {},
    };
  if (path === '/ai-models/model')
    return { id: 'model', name: 'Model', provider_name: 'custom' };
  if (path === '/ai-models/model/summary')
    return {
      ai_model_id: 'model',
      model_name: 'Model',
      provider_name: 'custom',
      model_identifier: 'model',
      period_start: '2026-01-01T00:00:00Z',
      period_end: '2026-01-02T00:00:00Z',
      total_requests: 0,
      successful_requests: 0,
      failed_requests: 0,
      token_usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
      estimated_cost: 0,
      requests_by_day: [],
      usage_by_session: [],
    } satisfies AIModelGatewayUsageSummaryResponse;
  if (path === '/flows/summary')
    return [
      {
        id: 'flow',
        name: 'Review',
        execution_stats: { total_execs: 1, since: '2026-01-01T00:00:00Z' },
      },
    ];
  if (/^\/flows(\/|$)|dismissals|^\/users$/.test(path)) return [];
  return { items: [], sessions: [], agents: [], next_cursor: null, total: 0 };
}

/** Every changed page of one console, under a message every 200 ms. */
export function checkLiveReads(modern: boolean): void {
  const frame = modern ? 'New' : 'Classic';
  describe(`${frame} pages under a stream of messages`, () => {
    const start = location.href;
    let clock: sinon.SinonFakeTimers;
    let reads: Read[];
    let send: () => void;
    let cache: ConsoleReadCache;

    beforeEach(() => {
      localStorage.clear();
      localStorage.setItem('accessToken', 'test-only');
      invalidateApiCaches();
      reads = [];
      const listeners: Array<{
        topic: string;
        heard: (message: any) => void;
        wants?: (message: any) => boolean;
      }> = [];
      sinon.stub(unifiedWebSocketManager, 'connect').resolves();
      sinon
        .stub(unifiedWebSocketManager, 'subscribe')
        .callsFake((topic: string, heard: any, wants?: any) => {
          const listener = { topic, heard, wants };
          listeners.push(listener);
          return () => {
            const at = listeners.indexOf(listener);
            if (at >= 0) listeners.splice(at, 1);
          };
        });
      const kinds: Array<[string, string]> = [
        ['gateway_activity', 'model_gateway_call'],
        ['runtime_sessions', 'runtime_session_started'],
        ['managed_agents', 'managed_agent_changed'],
        ['budget_health', 'budget_health_updated'],
        ['flow_executions', 'execution_started'],
        ['approvals', 'approval_created'],
        ['agent_control', 'agent_control_changed'],
      ];
      let sent = 0;
      send = () => {
        const [topic, type] = kinds[sent % kinds.length];
        const id = 'run-' + sent++;
        const message = {
          topic,
          type,
          execution_id: id,
          flow_id: 'flow',
          timestamp: new Date().toISOString(),
          payload: {
            ai_model_id: 'model',
            agent_id: 'agent',
            managed_agent_id: 'agent',
            status: 'RUNNING',
            flow_name: 'Review',
          },
        };
        for (const listener of [...listeners])
          if (
            listener.topic === topic &&
            (!listener.wants || listener.wants(message))
          )
            listener.heard(message);
      };
      sinon.stub(window, 'fetch').callsFake((input, init) => {
        const url = new URL(String(input), location.origin);
        const read: Read = {
          path: url.pathname + url.search,
          at: Date.now(),
          state: 'pending',
        };
        if (url.pathname.startsWith('/api/')) reads.push(read);
        // The identity is known by the time a page opens.
        const cost = /\/(users\/me|features)$/.test(url.pathname) ? 0 : READ_MS;
        return new Promise<Response>((resolve, reject) => {
          const signal = init?.signal;
          const stop = () => {
            if (read.state !== 'pending') return;
            read.state = 'aborted';
            reject(new DOMException('Aborted', 'AbortError'));
          };
          if (signal?.aborted) return stop();
          signal?.addEventListener('abort', stop);
          setTimeout(() => {
            if (read.state !== 'pending') return;
            read.state = 'done';
            resolve(
              Response.json(answer(url), { headers: { 'X-Total-Count': '1' } })
            );
          }, cost);
        });
      });
    });

    afterEach(() => {
      clock.restore();
      sinon.restore();
      endTestSession();
      localStorage.clear();
      invalidateApiCaches();
      history.replaceState(null, '', start);
    });

    for (const page of pages.filter((page) => page.modern === modern)) {
      it(`finishes ${page.name} and keeps its reads bounded`, async () => {
        history.replaceState(null, '', page.url);
        cache = startTestSession(page.modern);
        clock = sinon.useFakeTimers({
          now: Date.now(),
          toFake: [
            'setTimeout',
            'clearTimeout',
            'setInterval',
            'clearInterval',
            'Date',
          ],
        });
        const mounted = fixture<LitElement>(page.view(cache));
        const from = Date.now();
        while (Date.now() - from < MINUTES * 60_000) {
          send();
          await clock.tickAsync(EVENT_MS);
        }
        const element = await mounted;
        // A completed read can still leave the page with a rejected render.
        await element.updateComplete;
        const main = reads.filter((read) => page.main.test(read.path));
        const first = main.find((read) => read.state === 'done');
        expect(first, 'the first read finished').to.exist;
        // Slow identity and frame reads leave a few seconds before the page's.
        expect(first!.at - from).to.be.below(8_000);
        expect(
          reads.filter((read) => read.state === 'aborted').map((r) => r.path)
        ).to.deep.equal([]);
        const later = main.filter((read) => read.at - from >= 60_000);
        // Both ends of the window can hold a read.
        expect(later.length).to.be.at.most(
          page.most && page.most * (MINUTES - 1) + 1
        );
        for (const total of page.totals ?? []) {
          const renewed = reads.filter(
            (read) => read.at - from >= 60_000 && total.test(read.path)
          );
          expect(renewed.length).to.be.at.most(2 * (MINUTES - 1) + 1);
          expect(renewed.length, `${total} is renewed`).to.be.at.least(1);
        }
        if (page.most)
          expect(later.length, 'live activity still arrives').to.be.at.least(1);
        element.remove();
      });
    }
  });
}
