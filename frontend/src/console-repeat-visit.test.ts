/**
 * Opening a main page again shows its last answer at once.
 *
 * Every page here is visited once, left, and opened again while the server
 * answers nothing. A page that waits for a read before it shows what it
 * already knew fails, and so does one whose link reads something else ahead
 * of the visit than the page itself asks for.
 */
import { expect, waitUntil } from '@open-wc/testing';
import { LitElement } from 'lit';
import sinon from 'sinon';
import './setup-tests';
import { invalidateApiCaches } from './api';
import { type ConsoleQuery, ConsoleReadCache } from './console-read-cache';
import { type ConsoleSession, setConsoleSession } from './console-session';
import { LinkWarmer, WARM_DWELL_MS } from './console-warm';
import { unifiedWebSocketManager } from './services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from './utils/console-preferences';
import './views/authed/agent-detail-view';
import './views/authed/agent-inventory';
import './views/authed/audit-view';
import './views/authed/briefing-view';
import './views/authed/device-coverage';
import './views/authed/flow-execution-view';
import './views/authed/grouped-runs';
import './views/authed/inbox-view';
import './views/authed/members-view';
import './views/authed/model-providers';
import './views/authed/flows-view';
import './views/authed/sessions-collection';
import './views/authed/spend-console';
import './components/copilot-usage-panel';
import './components/person-access';
import './components/rule-directory';
import './components/server-inventory';

const NOW = '2026-12-20T09:00:00Z';
const session = {
  id: 'session',
  runtime_session_id: 'session',
  display_title: 'Sample session',
  title: 'Sample session',
  source: 'codex',
  agent_kind: 'codex',
  agent_name: 'Sample agent',
  state: 'idle',
  started_at: NOW,
  last_activity_at: NOW,
  duration_seconds: 60,
  turn_count: 1,
  request_count: 1,
  estimated_cost: 1,
  cost_withheld: false,
  currency: 'USD',
  unpriced_requests: 0,
  can_continue: false,
  control: null,
};
const spendWindow = {
  range: 'period',
  start: '2026-12-01T00:00:00Z',
  end: '2027-01-01T00:00:00Z',
  prior_start: '2026-11-01T00:00:00Z',
  label: 'December',
  closed: false,
};
const usage = {
  period_start: '2026-12-01T00:00:00Z',
  period_end: NOW,
  total_requests: 7,
  unpriced_requests: 0,
  estimated_cost: 1,
  usage_by_model: [
    {
      model_alias: 'sample/free',
      provider_name: 'Sample',
      request_count: 7,
      estimated_cost: 0,
      zero_priced_request_count: 7,
      total_tokens: 70,
    },
  ],
};

const runRow = {
  id: 'run',
  flow_id: 'flow',
  flow_name: 'Sample flow',
  status: 'SUCCEEDED',
  start_time: NOW,
  end_time: NOW,
  trigger_subject: '#7 Sample change',
  mcp_usage_logs: [],
  logs: [],
};

/** The first match wins, so counts come before their lists. */
const answers: [RegExp, unknown][] = [
  [
    /auth\/users\/me$/,
    { id: 'reader', account_id: 'account', permissions: null },
  ],
  [/executions\/run\/logs/, { logs: [], source: 'database', has_more: false }],
  [/executions\/run\/gateway-events/, { logs: [], source: 'database' }],
  [/flows\/executions\/run(\?|$)/, runRow],
  [
    /cases\/run\/run/,
    {
      kind: 'run',
      id: 'run',
      status: 'SUCCEEDED',
      flow_id: 'flow',
      flow_name: 'Sample flow',
      owner: 'Sample owner',
      owner_hidden: false,
      started_at: NOW,
      ended_at: NOW,
      failure_category: null,
      attempts: [],
      cost: {
        estimated_cost: 0.04,
        total_tokens: 10,
        input_tokens: 8,
        output_tokens: 2,
        api_requests: 1,
        tool_calls: 0,
        partial: false,
        unpriced_requests: 0,
        metered: true,
        spend_href: '/console/spend',
      },
      publications: [],
      publication_verified: false,
      can_retry: false,
      can_stop: false,
      links: [],
      record: {
        retention_days: 365,
        retention_class: 'evidence',
        can_open: true,
        events: [],
        more: false,
        missing: false,
        href: '/console/audit',
      },
    },
  ],
  [
    /agents\/agent\/activity/,
    {
      totals: {
        sessions: 86,
        tool_calls: 742,
        held: 16,
        denied: 8,
        last_seen: NOW,
      },
      cases: [],
      cases_visible: true,
      next_cursor: null,
    },
  ],
  [
    /agents\/agent(\?|$)/,
    {
      agent: {
        id: 'agent',
        runtime_session_id: null,
        display_name: 'Sample agent',
        session_source_type: 'codex',
        session_source_id: 'sample',
        session_reference: null,
        agent_kind: 'codex',
        lifecycle_state: 'active',
        lifecycle_updated_at: NOW,
        onboarding_state: 'fully_onboarded',
        owner_username: 'Sample owner',
        control_enabled: false,
        control_capabilities: [],
        tags: {},
      },
      aggregate: {
        session_count: 86,
        total_requests: 90,
        successful_requests: 90,
        failed_requests: 0,
        token_usage: {},
        estimated_cost: 26.84,
        unpriced_requests: 0,
      },
      devices: [],
      usage_by_model: [],
      activity_by_server: [],
      activity_by_tool: [],
      sessions: [],
    },
  ],
  [
    /effective-access\/samples/,
    {
      samples: [
        {
          tool_id: 'server/refund',
          tool_name: 'refund',
          server_name: 'Payments',
          reason: 'read',
          read_only: false,
          preview: {
            outcome: 'allowed',
            scope: 'saved',
            controlling: null,
            stages: [],
            assignments: [],
            credential: { upstream: { mode: 'member', auth_type: 'oauth' } },
            approval_route: null,
            unknowns: [],
            signin: [],
            if_signed_in: null,
          },
        },
      ],
    },
  ],
  [/person-access\/person\/activity\?.*count=true/, { total: 0, matched: 0 }],
  [
    /person-access\/person\/activity/,
    { first: null, items: [], next_cursor: null },
  ],
  [
    /person-access\/person(\?|$)/,
    {
      id: 'person',
      name: 'Sample person',
      active: true,
      self: false,
      can_manage: true,
      teams: [],
      roles: ['executor'],
      inherited: [],
      limits: [],
      servers: [],
    },
  ],
  [
    /cost\/copilot\?/,
    {
      metered_by_gateway: false,
      marker: 'Not metered by the gateway',
      period_start: '2026-12-01T00:00:00Z',
      period_end: NOW,
      connection: {
        id: 'connection',
        organization: 'example-org',
        enterprise: null,
        has_enterprise_token: false,
        seat_price_monthly: 19,
        currency: 'USD',
        is_active: true,
        last_synced_at: NOW,
        last_synced_day: '2026-12-19',
        last_error: null,
        per_user_billing_status: 'available',
        per_user_billing_reason: null,
        metrics_status: 'available',
        metrics_reason: null,
        last_warning: null,
      },
      seats: {
        total_seats: 1,
        plan_type: 'business',
        as_of: NOW,
        seat_price_monthly: 19,
        currency: 'USD',
        monthly_seat_estimate: 19,
        assigned: [
          {
            login: 'sample-login',
            last_activity_at: NOW,
            last_activity_editor: null,
          },
        ],
      },
      premium_requests: {
        total_net_amount: 1.6,
        currency: 'USD',
        per_user_status: 'available',
        per_user_unavailable_reason: null,
        org_aggregate_net_amount: null,
        unattributed_net_amount: null,
        aggregate_days: 0,
        by_developer: [
          { login: 'sample-login', net_amount: 1.6, net_quantity: 40 },
        ],
        by_model: [],
      },
      model_mix: [],
    },
  ],
  [
    /console\/inbox\/count/,
    {
      scope: 'own',
      count: 0,
      waiting: 1,
      decisions: 0,
      routed_to_me: 0,
      partial: false,
      decided: 0,
      mine: 0,
      by_kind: { limits: 1 },
      tools: [],
      mine_by_kind: {},
    },
  ],
  [
    /console\/inbox\/dismissed/,
    {
      scope: 'own',
      items: [
        {
          id: 'hidden',
          kind: 'limits',
          title: 'Sample dismissed limit',
          reason: 'expected',
          dismissed_at: NOW,
          evidence: {},
        },
      ],
    },
  ],
  [
    /console\/inbox(\?|$)/,
    {
      scope: 'own',
      items: [
        {
          id: 'limit:1',
          kind: 'limits',
          priority: 2,
          deadline: null,
          requested_at: NOW,
          decided_at: null,
          revision: '1',
          eligible: true,
          title: 'Sample budget reached its limit',
          detail: '',
          evidence: { scope: 'Sample', period: 'monthly' },
          case_id: null,
          fingerprint: '1',
          state: 'waiting',
        },
        {
          id: 'pricing:zero-priced:sample-free',
          kind: 'limits',
          priority: 3,
          deadline: null,
          requested_at: NOW,
          decided_at: null,
          revision: '1',
          eligible: true,
          title: 'sample-free is recorded at $0',
          detail: '3 requests in the last 7 days',
          evidence: { source: 'zero_price', model: 'sample-free', requests: 3 },
          case_id: null,
          fingerprint: 'zero:sample-free',
          state: 'waiting',
        },
      ],
      next_cursor: null,
    },
  ],
  [/gateway-usage\/summary/, usage],
  [/attention\/dismissals/, { items: [], total: 0 }],
  [
    /agents\/directory\?.*count=true/,
    { matched: 1, total: 1, managed: 1, kinds: [], sources: [] },
  ],
  [
    /agents\/directory/,
    {
      items: [
        {
          id: 'agent',
          name: 'Sample agent',
          agent_kind: 'codex',
          source: 'cli',
          state: 'active',
          owner: 'Sample person',
          seen: NOW,
          agent_id: 'agent',
          connections: [],
          agent: null,
        },
      ],
      nextCursor: null,
    },
  ],
  [/mcp-servers\/inventory\?.*count=true/, { matched: 1, total: 1, tools: 1 }],
  [
    /mcp-servers\/inventory/,
    {
      items: [
        {
          id: 'server',
          name: 'Sample server',
          shared: false,
          status: 'active',
          connection_mode: 'shared',
          auth_type: 'none',
          tool_prefix: null,
          tools: 1,
          no_rule: 0,
          unknown: 0,
          disabled: 0,
          last_scan_at: NOW,
        },
      ],
      nextCursor: null,
    },
  ],
  [
    /ai-models\/directory\?.*count_only=true/,
    {
      matched: 1,
      total: 1,
      unpriced: 0,
      health: {},
      providers: ['Sample'],
      requests: 1,
      tokens: 10,
      cost: 1,
      known_cost: 1,
      cost_withheld: false,
    },
  ],
  [
    /ai-models\/directory/,
    {
      items: [
        {
          id: 'model',
          name: 'Sample model',
          provider: 'Sample',
          provider_id: 'sample',
          connection: 'connection',
          ownership: 'Account',
          kind: 'llm',
          identifier: 'sample',
          alias: 'sample/model',
          default: false,
          health: 'Working',
          price: 'catalog',
          configured: 0,
          credentials: 'Stored',
          models: 1,
          failures: 0,
          unpriced: 0,
          requests: 1,
          tokens: 10,
          cost: 1,
          known_cost: 1,
          cost_withheld: false,
          alias_failures: [],
        },
      ],
      period_start: '2026-12-01T00:00:00Z',
      period_end: NOW,
      next_cursor: null,
      usage_available: true,
      cost_withheld: false,
    },
  ],
  [/console\/rules\/index\?.*count=true/, { matched: 1, total: 1 }],
  [
    /console\/rules\/index/,
    {
      items: [
        {
          id: 'rule',
          name: 'Sample rule',
          action: 'allow',
          priority: 1,
          is_enabled: true,
          tool_name: 'sample_tool',
          tool_source: 'builtin',
          source: 'builtin',
          workflow: null,
          case: null,
        },
      ],
      nextCursor: null,
    },
  ],
  [
    /runs\/count/,
    { matched: 1, total: 1, groups: { flow: 1, outcome: 1, cause: 1 } },
  ],
  [
    /runs\/groups/,
    {
      as_of: NOW,
      items: [
        {
          key: 'flow',
          label: 'Sample flow',
          runs: 1,
          failed: 0,
          affected_flows: 1,
          latest: null,
          estimated_cost_usd: 1,
          priced_runs: 1,
        },
      ],
      next_cursor: null,
    },
  ],
  [
    /people\?.*part=count/,
    {
      items: [],
      next_cursor: null,
      counts: {
        members: 1,
        invitations: 0,
        all_members: 1,
        open_invitations: 0,
      },
      role_origins: null,
    },
  ],
  [
    /people\?/,
    {
      items: [
        {
          key: 'm:person',
          kind: 'member',
          id: 'person',
          name: 'Sample person',
          email: 'person@example.com',
          state: 'active',
          role: { label: 'member', owner: false, extra: [], enforced: true },
          teams: [],
          sign_in: { user_source: 'local', email_verified: true },
        },
      ],
      next_cursor: null,
      counts: {},
      role_origins: null,
    },
  ],
  [
    /discovery-progress\?.*count=true/,
    {
      total: 1,
      channels: {},
      expected: 1,
      matched: 1,
      missing: 0,
      unmatched: 0,
      current: 1,
      locked: 0,
      failed: 0,
      discovered: 0,
      governed: 0,
      agents: 0,
      not_governed: 0,
      window_start: '2026-12-13T09:00:00Z',
      window_end: NOW,
    },
  ],
  [
    /discovery-progress/,
    {
      items: [
        {
          fingerprint: 'device',
          expected: true,
          state: 'current',
          channel: 'cli',
          label: 'Sample device',
          owners: 1,
          platform: 'macos',
          observed_at: NOW,
          received_at: NOW,
          discovered: 0,
          governed: 0,
          settings: 'current',
          extensions: {
            total: 0,
            needs_decision: 0,
            not_allowed: 0,
            changed: 0,
          },
        },
      ],
      next_cursor: null,
    },
  ],
  [
    /spend\/series/,
    {
      window: spendWindow,
      points: [
        {
          date: '2026-12-01',
          amount: 2,
          cumulative: 2,
          requests: 1,
          unpriced: 0,
        },
      ],
      total: 2,
      unpriced_requests: 0,
      last_observed: '2026-12-01',
      limit: null,
      remaining_usd: null,
      limit_note: null,
    },
  ],
  [/spend\/groups\/count/, { dimension: 'person', count: 1 }],
  [
    /spend\/groups/,
    {
      window: spendWindow,
      dimension: 'person',
      total_usd: 2,
      unpriced_requests: 0,
      groups: [
        {
          key: 'person',
          label: 'Sample person',
          amount: 2,
          share: 1,
          trend: null,
          trend_note: null,
          state: 'Estimated',
          requests: 1,
          unpriced: 0,
          free: 0,
          ranked: true,
          note: null,
        },
      ],
      offset: 0,
      limit: 50,
      has_more: false,
    },
  ],
  [/spend\/attention/, { message: null, budgets: [], price_gaps: [] }],
  [/audit-logs\/events\/count/, { matched: 1, total: 1 }],
  [
    /audit-logs\/events\/page/,
    {
      items: [
        {
          id: 'event',
          group: 'event:event',
          timestamp: NOW,
          action: 'login',
          resource_type: 'session',
          resource_id: '1',
          status: 'success',
          actor: 'Sample person',
          actor_kind: 'person',
          details: {},
          retention: {
            record_class: 'audit',
            days: 365,
            source: 'default',
            held: false,
            eligible_at: null,
            purge_enabled: false,
            dry_run: false,
          },
        },
      ],
      nextCursor: null,
      focus_at: null,
    },
  ],
  [
    /sessions\/query/,
    {
      cost_withheld: false,
      items: [session],
      total: 1,
      next_cursor: null,
      snapshot: NOW,
      coverage: null,
    },
  ],
  [/account\/details/, { id: 'account', organization_name: 'Sample account' }],
];

const flow = {
  id: 'flow',
  account_id: 'account',
  name: 'Sample flow',
  description: '',
  trigger_event_source: 'github',
  trigger_event_types: [],
  agent_type: 'codex',
  is_enabled: true,
  is_preset: false,
  source_preset_id: null,
  schedule_state: null,
  retired_at: null,
  execution_stats: null,
};

function answer(url: string): Response {
  if (/\/flows(\/summary)?\?/.test(url))
    return new Response(JSON.stringify([flow]), {
      status: 200,
      headers: { 'X-Total-Count': '1' },
    });
  const match = answers.find(([pattern]) => pattern.test(url));
  // What a page only adds to its list may be missing here.
  return match
    ? new Response(JSON.stringify(match[1]), { status: 200 })
    : new Response('{}', { status: 404 });
}

interface Page {
  name: string;
  path: string;
  mount(session: ConsoleSession): HTMLElement;
  /** Words of the list that only an answer of the server can hold. */
  shows: string[];
  /** The link reads the first page ahead of a visit. */
  warm?: boolean;
}

const element = (
  tag: string,
  properties: (session: ConsoleSession) => object = () => ({})
): Page['mount'] => {
  return (session) =>
    Object.assign(document.createElement(tag), properties(session));
};
const withSession = (session: ConsoleSession): object => ({ session });

const pages: Page[] = [
  {
    name: 'Home',
    path: '/console',
    mount: element('briefing-view'),
    shows: ['Sample account', '1 working now', 'Sample budget reached'],
  },
  {
    name: 'Inbox',
    path: '/console/inbox',
    mount: element('inbox-view'),
    shows: [
      'Sample budget reached its limit',
      'sample-free is recorded at $0',
      'Dismissed (1)',
    ],
    warm: true,
  },
  {
    name: 'Agents',
    path: '/console/agents',
    mount: element('agent-inventory', (session) => ({
      session,
      actions: () => [],
    })),
    shows: ['Sample agent'],
    warm: true,
  },
  {
    name: 'People',
    path: '/console/people',
    mount: element('members-view'),
    shows: ['Sample person'],
    warm: true,
  },
  {
    name: 'Devices',
    path: '/console/devices',
    mount: element('device-coverage'),
    shows: ['Sample device'],
    warm: true,
  },
  {
    name: 'Tools',
    path: '/console/tools',
    mount: element('server-inventory', (session) => ({
      session,
      address: location.origin + '/console/tools',
    })),
    shows: ['Sample server'],
    warm: true,
  },
  {
    name: 'Models',
    path: '/console/models',
    mount: element('model-directory'),
    shows: ['Sample model'],
    warm: true,
  },
  {
    name: 'Rules',
    path: '/console/rules',
    mount: element('rule-directory', (session) => ({
      session,
      address: location.origin + '/console/rules',
    })),
    shows: ['Sample rule'],
    warm: true,
  },
  {
    name: 'Flows',
    path: '/console/flows',
    mount: element('flows-view'),
    shows: ['Sample flow'],
    warm: true,
  },
  {
    name: 'Runs',
    path: '/console/runs',
    mount: element('console-runs-page', withSession),
    shows: ['Sample flow'],
    warm: true,
  },
  {
    name: 'Sessions',
    path: '/console/sessions',
    mount: element('sessions-collection', withSession),
    shows: ['Sample session'],
    warm: true,
  },
  {
    name: 'Audit log',
    path: '/console/audit',
    mount: element('audit-view'),
    shows: ['Sample person'],
    warm: true,
  },
  {
    name: 'Spend',
    path: '/console/spend',
    mount: element('spend-console'),
    shows: ['Sample person', '$2.00'],
    warm: true,
  },
  {
    name: 'An agent',
    path: '/console/agents/agent',
    mount: () => {
      const el = document.createElement('agent-detail-view');
      el.onBeforeEnter({ params: { agentId: 'agent' }, search: '' });
      return el;
    },
    shows: ['Sample agent', '742', '$26.84'],
  },
  {
    name: 'A run',
    path: '/console/runs/run',
    mount: element('flow-execution-view', () => ({ executionId: 'run' })),
    shows: ['Sample flow'],
  },
  {
    name: 'A person',
    path: '/console/people/person',
    mount: element('person-access', () => ({ memberId: 'person' })),
    shows: ['Sample person', 'Refund on Payments'],
  },
  {
    name: 'Imports',
    path: '/console/spend/imports',
    mount: element('copilot-usage-panel', () => ({
      startDate: '2026-12-01T00:00:00Z',
      endDate: NOW,
      keptRange: 'last-30',
    })),
    shows: ['sample-login'],
  },
];

/** The text a person can read, through open shadow roots. */
function textOf(root: Node): string {
  let text = '';
  for (const node of root.childNodes) {
    if (node.nodeType === Node.TEXT_NODE) text += node.textContent;
    else if (node instanceof HTMLElement || node instanceof SVGElement) {
      if (['STYLE', 'SCRIPT'].includes(node.tagName)) continue;
      if (node instanceof HTMLElement && node.hidden) continue;
      if (node.shadowRoot) text += textOf(node.shadowRoot);
      text += ' ' + textOf(node);
    }
  }
  return text.replace(/\s+/g, ' ');
}
const missing = (page: Page, el: HTMLElement): string[] => {
  const text = textOf(el) + textOf(el.shadowRoot ?? el);
  return page.shows.filter((words) => !text.includes(words));
};

/** Render what is already known. No timer and no answer can add to it. */
async function settle(el: Node): Promise<void> {
  for (let turn = 0; turn < 12; turn++) {
    const parts: Promise<unknown>[] = [];
    const walk = (node: Node): void => {
      if (node instanceof LitElement) parts.push(node.updateComplete);
      if (node instanceof Element && node.shadowRoot) walk(node.shadowRoot);
      node.childNodes.forEach(walk);
    };
    walk(el);
    await Promise.all(parts);
  }
}

describe('opening a main page again', () => {
  let host: HTMLElement;
  let cache: ConsoleReadCache;
  let current: ConsoleSession;
  let silent: boolean;
  let requests: string[];
  let reads: sinon.SinonSpy;
  /**
   * What was read into the cache. Requests are no measure of that: a page an
   * earlier test removed can still send its last one.
   */
  const resources = (): string[] =>
    reads.args.map(([query]: [ConsoleQuery]) => query.resource);
  /** Rest on a link until its own read starts, and tell when it has ended. */
  const restOn = async (
    own: ConsoleReadCache,
    path: string
  ): Promise<{ settled: Promise<unknown> }> => {
    const calls = () => reads.getCalls().filter((c) => c.thisValue === own);
    new LinkWarmer().rest(path);
    await waitUntil(() => calls().length, 'nothing was read ahead');
    const settled = calls().map((call) => call.returnValue.refresh);
    return { settled: Promise.all(settled) };
  };
  /** The server is silent, so whatever appears can only come from the cache. */
  const paints = async (
    page: Page,
    el: HTMLElement,
    held: () => string
  ): Promise<void> => {
    await waitUntil(() => !missing(page, el).length).catch(() => {
      expect.fail(
        `${page.name} did not paint ${missing(page, el)} from the cache. ` +
          `Requests: ${requests.join(', ') || 'none'}. Cache: ${held()}`
      );
    });
  };
  /** What the cache answers a page's reads with, for a failure message. */
  const watchCache = (): (() => string) => {
    const peek = sinon.spy(cache, 'peek');
    return () =>
      peek
        .getCalls()
        .map(
          ({ args: [query], returnValue }) =>
            query.resource + (returnValue ? ' held' : ' empty')
        )
        .join(', ');
  };
  const start = location.href;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    invalidateApiCaches();
    resetConsolePreferencesForTest();
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account: 'account',
      scope: 'own',
      accessRevision: '1',
    });
    current = { enabled: true, permissions: null, cache };
    setConsoleSession(current);
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    reads = sinon.spy(ConsoleReadCache.prototype, 'read');
    silent = false;
    requests = [];
    sinon.stub(window, 'fetch').callsFake((input) => {
      const url = String(input instanceof Request ? input.url : input);
      requests.push(url);
      return silent
        ? new Promise<Response>(() => {})
        : Promise.resolve(answer(url));
    });
    host = document.createElement('div');
    document.body.append(host);
  });

  afterEach(() => {
    host.remove();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.clear();
    history.replaceState(null, '', start);
  });

  for (const page of pages) {
    it(`${page.name} shows its last answer before the server replies`, async () => {
      history.replaceState(null, '', page.path);
      const first = page.mount(current);
      host.append(first);
      await waitUntil(
        () => !missing(page, first).length,
        `${page.name} never showed its first answer`,
        { timeout: 5000 }
      );
      first.remove();

      silent = true;
      history.replaceState(null, '', page.path);
      const held = watchCache();
      const again = page.mount(current);
      host.append(again);
      await paints(page, again, held);
    });

    it(`${page.name} never shows its last answer to another person`, async () => {
      history.replaceState(null, '', page.path);
      const first = page.mount(current);
      host.append(first);
      await waitUntil(() => !missing(page, first).length, undefined, {
        timeout: 5000,
      });
      first.remove();

      silent = true;
      cache = new ConsoleReadCache({
        ...cache.scope,
        person: 'someone-else',
        effectivePerson: 'someone-else',
      });
      current = { ...current, cache };
      setConsoleSession(current);
      history.replaceState(null, '', page.path);
      const theirs = page.mount(current);
      host.append(theirs);
      await settle(theirs);
      await new Promise((resolve) => setTimeout(resolve, 50));
      await settle(theirs);
      expect(missing(page, theirs)).to.eql(page.shows);
    });

    if (!page.warm) continue;
    it(`${page.name} shows what resting on its link read`, async () => {
      await (
        await restOn(cache, page.path)
      ).settled;

      silent = true;
      history.replaceState(null, '', page.path);
      const held = watchCache();
      const el = page.mount(current);
      host.append(el);
      // A warm read brings the list, never the parts beside it.
      const list = { ...page, shows: page.shows.slice(0, 1) };
      await paints(list, el, held);
    });

    it(`${page.name} loses nothing when it opens during that read`, async () => {
      const visit = async (scope: string, early: boolean): Promise<string> => {
        const own = new ConsoleReadCache({ ...cache.scope, account: scope });
        const session = { ...current, cache: own };
        setConsoleSession(session);
        invalidateApiCaches();
        let release!: () => void;
        const gate = new Promise<void>((resolve) => (release = resolve));
        let open = 0;
        requests = [];
        (window.fetch as sinon.SinonStub).callsFake(async (input) => {
          const url = String(input instanceof Request ? input.url : input);
          requests.push(url);
          open++;
          if (early) await gate;
          setTimeout(() => open--);
          return answer(url);
        });
        history.replaceState(null, '', page.path);
        if (early) {
          await restOn(own, page.path);
        }
        const el = page.mount(session);
        host.append(el);
        await settle(el);
        release();
        await waitUntil(() => !missing(page, el).length);
        // Every part beside the list has answered as well.
        for (let quiet = 0; quiet < 3; quiet = open ? 0 : quiet + 1)
          await new Promise((resolve) => setTimeout(resolve, 20));
        await settle(el);
        const text = textOf(el.shadowRoot!);
        el.remove();
        return text;
      };
      const plain = await visit('plain', false);
      expect(await visit('early', true)).to.equal(plain);
    });
  }

  it('reads nothing while the pointer sweeps over the links', async () => {
    const warmer = new LinkWarmer();
    for (const { path } of pages) {
      warmer.rest(path);
      warmer.leave();
    }
    await new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS * 2));
    expect(resources()).to.eql([]);
  });

  it('reads one page at a time and only the latest link after it', async () => {
    const warmer = new LinkWarmer();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      requests.push(String(input));
      await gate;
      return answer(String(input));
    });
    const dwell = (): Promise<void> =>
      new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS + 20));
    warmer.rest('/console/agents');
    await waitUntil(() => reads.callCount === 1);
    warmer.rest('/console/tools');
    await dwell();
    warmer.rest('/console/people');
    await dwell();
    expect(resources()).to.have.length(1);
    release();
    await waitUntil(() => !warmer.busy);
    expect(resources()).to.have.length(2);
    expect(requests.some((url) => url.includes('/people?'))).to.be.true;
    expect(requests.some((url) => url.includes('/inventory?'))).to.be.false;
  });

  it('drops a waiting link when the scope changes', async () => {
    const warmer = new LinkWarmer();
    warmer.rest('/console/agents');
    const other = new ConsoleReadCache({ ...cache.scope, account: 'other' });
    setConsoleSession({ ...current, cache: other });
    await new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS * 3));
    await waitUntil(() => !warmer.busy);
    expect(resources()).to.eql([]);
  });

  it('never reads a page the person may not open', async () => {
    setConsoleSession({ ...current, permissions: ['view_agents'] });
    const warmer = new LinkWarmer();
    for (const path of [
      'people',
      'models',
      'rules',
      'audit',
      'spend',
      'runs',
    ]) {
      warmer.rest('/console/' + path);
      await new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS + 10));
      await waitUntil(() => !warmer.busy);
    }
    expect(resources()).to.eql([]);
  });

  it('shows a page its own refusal when it opens during a refused read ahead', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      requests.push(String(input));
      // Only the list is refused, so nothing else can end the scope.
      if (!String(input).includes('part=page')) return new Promise(() => {});
      await gate;
      return new Response('{}', { status: 403 });
    });
    const { settled } = await restOn(cache, '/console/people');
    settled.catch(() => {});
    history.replaceState(null, '', '/console/people');
    const page = pages.find(({ name }) => name === 'People')!;
    host.append(page.mount(current));
    release();
    await waitUntil(() => cache.disposed, 'the refusal never ended the scope');
  });

  it('keeps the scope when a read ahead is refused', async () => {
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      requests.push(String(input));
      return new Response('{}', { status: 403 });
    });
    const warmer = new LinkWarmer();
    warmer.rest('/console/people');
    await waitUntil(() => reads.called && !warmer.busy);
    expect(cache.disposed).to.be.false;
  });

  it('drops the queued link when the pointer rests somewhere else', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    (window.fetch as sinon.SinonStub).callsFake(async (input) => {
      await gate;
      return answer(String(input));
    });
    const dwell = (): Promise<void> =>
      new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS + 20));
    const warmer = new LinkWarmer();
    warmer.rest('/console/agents');
    await waitUntil(() => reads.called);
    warmer.rest('/console/models');
    await dwell();
    // The first read ends while the third link is still waiting out its dwell.
    warmer.rest('/console/people');
    release();
    await waitUntil(() => reads.callCount > 1 && !warmer.busy);
    expect(resources()).to.have.length(2);
    expect(resources()).not.to.include('models');
  });

  it('starts no read for a link that carries a selection', async () => {
    const warmer = new LinkWarmer();
    warmer.rest('/console/people?state=pending');
    await new Promise((resolve) => setTimeout(resolve, WARM_DWELL_MS * 2));
    expect(resources()).to.eql([]);
  });
});
