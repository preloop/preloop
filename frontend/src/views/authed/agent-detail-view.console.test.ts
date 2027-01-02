/**
 * The agent page in the new console: header facts, six range totals, recent
 * cases, five sessions, Talk and Open in window, tabs and old links.
 * Synthetic data only; every request is answered by a local stub.
 */
import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { render as litRender } from 'lit';
import sinon from 'sinon';

import './agent-detail-view.ts';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { forgetAgentCopies } from '../../agent-page-api';
import { invalidateApiCaches } from '../../api';
import { resetSessionWindowsForTests } from '../../utils/session-window';
import type { AgentDetailView } from './agent-detail-view';

type Json = Record<string, unknown>;

function agent(overrides: Json = {}): Json {
  return {
    id: 'agent-1',
    runtime_session_id: 'rs-1',
    display_name: 'Example Agent',
    session_source_type: 'claude_code',
    session_source_id: 'claude-code-example',
    session_reference: null,
    agent_kind: 'claude_code',
    enrolled_via: 'runtime_session_token',
    lifecycle_state: 'active',
    lifecycle_updated_at: '2026-12-01T10:00:00Z',
    onboarding_state: 'fully_onboarded',
    live_validation_supported: true,
    live_validation_passed: true,
    owner_user_id: 'user-1',
    owner_username: 'Example owner',
    owner_email: 'owner@example.com',
    control_enabled: true,
    control_online: true,
    control_state: 'online',
    control_capabilities: ['send_text_prompt'],
    tags: {},
    ...overrides,
  };
}

function sessionRow(id: string, overrides: Json = {}): Json {
  return {
    id,
    runtime_session_id: id,
    conversation_id: null,
    execution_id: null,
    flow_id: null,
    title: 'Look up a support request',
    display_title: 'Look up a support request',
    terminal_location: null,
    source: 'claude_code',
    state: 'live',
    agent_id: 'agent-1',
    agent_kind: 'claude_code',
    agent_name: 'Example Agent',
    model: null,
    started_at: '2026-12-16T09:00:00Z',
    last_activity_at: '2026-12-16T09:30:00Z',
    last_exchange_at: null,
    duration_seconds: 60,
    turn_count: 2,
    request_count: 3,
    estimated_cost: 0.42,
    cost_withheld: false,
    unpriced_requests: 0,
    currency: 'USD',
    can_continue: true,
    control: {
      version: '1',
      delivery: 'send',
      mode: null,
      turn_state: null,
      controller: 'you',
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

interface World {
  agent: Json;
  activity: Json | (() => Promise<Response>);
  sessions: (body: Json) => Json[];
  newest: Json[];
  credentials: Json[];
  rules: Json;
  limit?: Json;
  requests: Array<{ url: string; body?: Json }>;
}

let world: World;
const PANELS = (globalThis as { W09_PANELS?: string[] }).W09_PANELS ?? [
  'notes',
  'vnc',
  'ssh',
  'dashboard',
  'associated-flows',
];
let fetchStub: sinon.SinonStub;

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function defaultWorld(): World {
  return {
    agent: agent(),
    activity: {
      totals: {
        sessions: 86,
        tool_calls: 742,
        held: 16,
        denied: 8,
        last_seen: '2026-12-16T09:59:00Z',
      },
      cases: [
        {
          id: 'case-1',
          kind: 'approval',
          tool_name: 'read_customer',
          server_name: 'billing',
          summary: 'Read a customer record',
          status: 'approved',
          approver: 'Example owner',
          approver_hidden: false,
          decided_by_rule: false,
          requested_at: '2026-12-16T09:58:00Z',
          resolved_at: '2026-12-16T09:59:00Z',
          href: '/console/approval/case-1',
        },
      ],
      cases_visible: true,
      next_cursor: null,
    },
    sessions: () => [
      sessionRow('s-1', {
        terminal_location: { multiplexer: 'herdr', tab_label: 'api-fixes' },
      }),
      sessionRow('s-2', { title: 'Check refund retries', state: 'ended' }),
    ],
    newest: [sessionRow('s-1')],
    credentials: [
      {
        id: 'k1',
        name: 'laptop',
        scopes: [],
        status: 'active',
        created_at: '2026-12-01T00:00:00Z',
      },
      { id: 'expired', status: 'active', expires_at: '2020-01-01T00:00:00Z' },
      {
        id: 'k2',
        name: 'old',
        scopes: [],
        status: 'revoked',
        created_at: '2026-11-01T00:00:00Z',
      },
    ],
    rules: { search: [{ id: 'r1' }, { id: 'r2' }], refund: [{ id: 'r3' }] },
    requests: [],
  };
}

async function route(
  input: RequestInfo | URL,
  init?: RequestInit
): Promise<Response> {
  const url = typeof input === 'string' ? input : input.toString();
  const body = init?.body ? (JSON.parse(String(init.body)) as Json) : undefined;
  world.requests.push({ url, body });
  if (url.endsWith('/auth/users/me')) {
    const session = currentConsoleSession()!;
    return json({
      id: session.cache.scope.effectivePerson,
      account_id: session.cache.scope.account,
      permissions: session.permissions,
    });
  }
  if (url.includes('/sessions/query')) {
    const limit = Number(body?.limit ?? 50);
    const items = limit === 1 ? world.newest : world.sessions(body ?? {});
    return json({
      items,
      cost_withheld: false,
      total: items.length,
      next_cursor: null,
      snapshot: 's',
      coverage: null,
    });
  }
  if (
    url.includes('/agents/agent-1/activity') ||
    url.includes('/agents/agent-2/activity')
  ) {
    if (typeof world.activity === 'function') return world.activity();
    return json(world.activity);
  }
  if (url.includes('/governance'))
    return json({
      config: { tool_rules: world.rules },
      ...(world.limit ?? {}),
    });
  if (url.endsWith('/credentials')) return json(world.credentials);
  if (/\/agents\/agent-[12](\?|$)/.test(url)) {
    const id = url.includes('agent-2') ? 'agent-2' : 'agent-1';
    return json({
      agent: {
        ...world.agent,
        id,
        display_name:
          id === 'agent-2' ? 'Second Agent' : world.agent.display_name,
      },
      aggregate: {
        session_count: 99,
        total_requests: 900,
        successful_requests: 890,
        failed_requests: 10,
        token_usage: {
          prompt_tokens: 1,
          completion_tokens: 1,
          total_tokens: 2,
        },
        estimated_cost: 26.84,
        unpriced_requests: 0,
        latest_model_alias: null,
        latest_provider_name: null,
        last_request_at: '2026-12-16T09:50:00Z',
      },
      devices: [],
      usage_by_model: [],
      activity_by_server: [],
      activity_by_tool: [],
      sessions: [],
    });
  }
  if (url.includes('/notes')) return json({ notes: [], total: 3 });
  return json({}, 404);
}

async function mount(
  search = '',
  heading = 'h1[data-agent-heading]'
): Promise<AgentDetailView> {
  const element = document.createElement(
    'agent-detail-view'
  ) as AgentDetailView;
  window.history.replaceState(null, '', '/console/agents/agent-1' + search);
  element.onBeforeEnter({ params: { agentId: 'agent-1' }, search });
  await fixture(element);
  await waitUntil(() => element.shadowRoot!.querySelector(heading), 'heading', {
    timeout: 3000,
  });
  return element;
}

const $ = <T extends Element = HTMLElement>(
  el: AgentDetailView,
  selector: string
) => el.shadowRoot!.querySelector<T>(selector);
const $$ = <T extends Element = HTMLElement>(
  el: AgentDetailView,
  selector: string
) => Array.from(el.shadowRoot!.querySelectorAll<T>(selector));

describe('AgentDetailView in the new console', () => {
  const originalUrl = window.location.href;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    invalidateApiCaches();
    resetSessionWindowsForTests();
    sessionStorage.removeItem('preloop.agent-page.return');
    world = defaultWorld();
    fetchStub = sinon.stub(window, 'fetch').callsFake(route);
    setNewConsoleForTest(true);
    setConsoleSession({
      enabled: true,
      permissions: [
        'view_agents',
        'manage_account',
        'view_runtime_sessions',
        'view_cost',
        'view_approvals',
        'control_managed_agent',
      ],
      cache: new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        accessRevision: '1',
      }),
    });
  });

  afterEach(() => {
    window.history.replaceState(null, '', originalUrl);
    fetchStub.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    sinon.restore();
  });

  it('shows linked header values, the six totals, cases and sessions without a viewer', async () => {
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-rules-link"]'));
    const facts = $(el, '[data-testid="agent-header-facts"]')!.textContent!;
    expect(facts).to.contain('Example owner');
    expect(
      $(el, '[data-testid="agent-connections-link"]')!.textContent
    ).to.match(/1\s+connection/);
    expect($(el, '[data-testid="agent-rules-link"]')!.textContent).to.match(
      /3\s+rules/
    );
    expect($(el, '.page-crumb a')!.getAttribute('href')).to.equal(
      '/console/agents'
    );
    expect(document.title).to.contain('Example Agent');

    await waitUntil(() => !$(el, '[data-testid="agent-facts"] sl-skeleton'));
    const strip = $(el, '[data-testid="agent-facts"]')!.textContent!.replace(
      /\s+/g,
      ' '
    );
    for (const word of [
      'Sessions 86',
      'Tool calls 742',
      'Held 16',
      'Denied 8',
      'Cost $26.84 est.',
      'Last seen',
    ])
      expect(strip).to.contain(word);

    await waitUntil(() => $$(el, '[data-testid="agent-session"]').length === 2);
    expect($(el, '[data-testid="agent-case"]')!.textContent).to.contain(
      'Read a customer record.'
    );
    expect(
      $(el, '[data-testid="agent-case"] a')!.getAttribute('href')
    ).to.equal('/console/approval/case-1');
    expect(
      $(el, '[data-testid="agent-case"] .chip')!.getAttribute('variant')
    ).to.equal('success');
    expect(
      $$(el, '[data-testid="agent-session"] .chip').map((chip) =>
        chip.getAttribute('variant')
      )
    ).to.eql(['success', 'neutral']);
    const first = $(el, '[data-testid="agent-session"] .ap-title-link')!;
    expect(first.textContent!.trim()).to.equal(
      'api-fixes · Look up a support request'
    );
    expect(first.getAttribute('href')).to.equal(
      '/console/sessions/s-1?mode=live'
    );
    expect($(el, 'preloop-session-observer')).to.equal(null);
    expect(
      $$(el, '[role="tab"]').map((tab) => tab.textContent!.trim())
    ).to.deep.equal(['Activity', 'Access', 'Rules', 'Cost', 'Extensions']);
  });

  it('replaces the kept copy with the live answer', async () => {
    const query = { resource: 'agent-identity', filters: { agent: 'agent-1' } };
    (await mount()).remove();
    world.agent = agent({ display_name: 'Renamed agent' });
    await waitUntil(() => currentConsoleSession()!.cache.peek(query));
    const el = await mount();
    await waitUntil(() =>
      $(el, 'h1[data-agent-heading]')!.textContent!.includes('Renamed agent')
    );
  });

  it('asks again after a gap, past a kept copy and a spend read from before it', async () => {
    startLive();
    try {
      (await mount()).remove();
      const totals = {
        resource: 'agent-totals',
        filters: { agent: 'agent-1', range: 'last-30' },
      };
      const cache = currentConsoleSession()!.cache;
      await waitUntil(() => cache.peek(totals));
      // This visit's spend read hangs; its answer is from before the gap.
      let spendReads = 0;
      fetchStub.callsFake((input: RequestInfo | URL, init?: RequestInit) =>
        /\/agents\/agent-1\?.*include=aggregate/.test(String(input)) &&
        ++spendReads === 1
          ? new Promise<Response>(() => {})
          : route(input, init)
      );
      const el = await mount();
      await waitUntil(() => spendReads === 1);
      dropLive();
      world.agent = agent({ display_name: 'Renamed in the gap' });
      returnLive();
      await waitUntil(
        () =>
          $(el, 'h1[data-agent-heading]')!.textContent!.includes(
            'Renamed in the gap'
          ),
        'the kept name stayed',
        { timeout: 4000 }
      );
      await waitUntil(() => spendReads === 2, 'spend was not read again');
    } finally {
      endLive();
    }
  });

  it('drops the kept copy when the server no longer answers for it', async () => {
    (await mount()).remove();
    const query = { resource: 'agent-identity', filters: { agent: 'agent-1' } };
    await waitUntil(() => currentConsoleSession()!.cache.peek(query));
    fetchStub.callsFake(async (input: RequestInfo | URL, init?: RequestInit) =>
      /\/agents\/agent-1\?.*include=&/.test(String(input))
        ? json({}, 404)
        : route(input, init)
    );
    const el = document.createElement('agent-detail-view') as AgentDetailView;
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '' });
    await fixture(el);
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Failed'));
    expect($(el, 'h1[data-agent-heading]')).to.equal(null);
    expect(currentConsoleSession()!.cache.peek(query)).to.equal(undefined);
  });

  it('keeps nothing of a spend read under way when the copies are forgotten', async () => {
    const el = await mount();
    const cache = currentConsoleSession()!.cache;
    const query = {
      resource: 'agent-totals',
      filters: { agent: 'agent-1', range: 'last-30' },
    };
    await waitUntil(() => cache.peek(query));
    const held = Promise.withResolvers<object>();
    const { refresh } = cache.read(query, () => held.promise);
    forgetAgentCopies('agent-totals');
    held.resolve({ aggregate: { estimated_cost: 4 } });
    await refresh;
    expect(cache.peek(query)).to.equal(undefined);
    el.remove();
  });

  it('never keeps a withheld price', async () => {
    world.agent = agent({ cost_withheld: true });
    await mount();
    const cache = currentConsoleSession()!.cache;
    await waitUntil(() =>
      cache.peek({ resource: 'agent-identity', filters: { agent: 'agent-1' } })
    );
    const totals = cache.peek<{ aggregate: unknown }>({
      resource: 'agent-totals',
      filters: { agent: 'agent-1', range: 'last-30' },
    });
    expect(totals?.value.aggregate ?? null).to.equal(null);
  });

  it('offers sharing in the header, read only for an agent shared with you', async () => {
    type Mount = HTMLElement & { context: Json };
    const sharing = (el: AgentDetailView) =>
      $<Mount>(
        el,
        '.ap-head-actions capability-extension[name="resource-access"]'
      )!;
    const own = await mount();
    expect(sharing(own).context).to.deep.equal({
      kind: 'managed_agent',
      resourceId: 'agent-1',
      sharedFrom: undefined,
      readOnly: undefined,
    });
    // Without the capability the slot stays empty.
    expect(sharing(own).querySelector('resource-access-panel')).to.equal(null);
    own.remove();
    world.agent = agent({
      is_shared: true,
      read_only: true,
      owner_name: 'Example parent',
    });
    // The page returns with its kept copy; the live answer corrects it.
    const shared = await mount();
    await waitUntil(() => sharing(shared).context.readOnly === true);
    expect(sharing(shared).context.sharedFrom).to.equal('Example parent');
  });

  it('links All sessions with the agent, range and state and filters only the five', async () => {
    const el = await mount('?range=last-7');
    await waitUntil(() => $(el, '[data-testid="agent-all-sessions"]'));
    const link = () =>
      new URL(
        $(el, '[data-testid="agent-all-sessions"]')!.getAttribute('href')!,
        location.origin
      );
    expect(link().pathname).to.equal('/console/sessions');
    expect(link().searchParams.get('agentId')).to.equal('agent-1');
    expect(link().searchParams.get('range')).to.equal('last-7');
    expect(link().searchParams.has('status')).to.equal(false);

    const activityReads = world.requests.filter((r) =>
      r.url.includes('/activity')
    ).length;
    const select = $<HTMLSelectElement>(el, 'agent-page-activity select')!;
    select.value = 'ended';
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    await waitUntil(() => link().searchParams.get('status') === 'ended');
    const query = world.requests
      .filter(
        (r) =>
          r.url.includes('/sessions/query') && (r.body?.limit as number) === 5
      )
      .pop()!;
    expect((query.body!.filters as Json).state).to.equal('ended');
    expect((query.body!.filters as Json).agent_id).to.equal('agent-1');
    // The filter leaves the facts and cases alone, and lands in the address.
    expect(
      world.requests.filter((r) => r.url.includes('/activity')).length
    ).to.equal(activityReads);
    expect(new URL(location.href).searchParams.get('status')).to.equal('ended');
  });

  it('withdraws recent prices, Talk and retained session facts on independent refusals', async () => {
    const el = await mount();
    const rows = () => $$(el, '[data-testid="agent-session"]');
    await waitUntil(() => rows()[0]?.textContent?.includes('0.42'));
    el['clearSpend']();
    await el.updateComplete;
    expect(rows()[0].textContent).not.to.include('0.42');
    el['clearSessions']();
    await el.updateComplete;
    await el['refreshPageSessions']();
    expect(el['newestSession']).to.equal(null);
    expect(rows()).to.be.empty;
    expect($(el, '[data-testid="agent-talk"]')).to.equal(null);
  });

  it('withholds restricted counts, costs and session reads even for a stale response', async () => {
    setConsoleSession({
      enabled: true,
      permissions: ['view_agents'],
      cache: new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'viewer',
        effectivePerson: 'viewer',
        accessRevision: '2',
      }),
    });
    const el = await mount('?tab=cost');
    await waitUntil(() => !$(el, '[data-testid="agent-facts"] sl-skeleton'));
    expect(
      world.requests.some((r) =>
        /sessions\/query|include=aggregate|include=usage_by_model/.test(r.url)
      )
    ).to.be.false;
    expect($(el, '[data-testid="agent-talk"]')).to.equal(null);
    expect($(el, '[data-testid="agent-case"]')).to.equal(null);
    expect($(el, '[data-testid="agent-session"]')).to.equal(null);
    expect($(el, '[data-testid="agent-facts"]')!.textContent).not.to.match(
      /742|26\.84|86|99|16/
    );
    expect($(el, '[data-tab="cost"]')).to.equal(null);
    expect(el['pageTab']).to.equal('activity');
  });

  it('opens Cost on a reload, when permissions arrive after the address', async () => {
    const scope = currentConsoleSession()!.cache.scope;
    setConsoleSession(null);
    const el = document.createElement('agent-detail-view') as AgentDetailView;
    window.history.replaceState(null, '', '/console/agents/agent-1?tab=cost');
    el.onBeforeEnter({ params: { agentId: 'agent-1' }, search: '?tab=cost' });
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache(scope),
    });
    await fixture(el);
    await waitUntil(
      () =>
        $(el, '[data-tab="cost"]')?.getAttribute('aria-current') === 'page' ||
        $(el, '[data-tab="cost"]')?.getAttribute('aria-selected') === 'true'
    );
    expect(new URL(location.href).searchParams.get('tab')).to.equal('cost');
  });

  it('keeps the original tab free of return markers on modified clicks', async () => {
    const el = await mount();
    const selector = '[data-testid="agent-session"] a';
    await waitUntil(() => $(el, selector));
    const link = $(el, selector)!;
    link.addEventListener('click', (event) => event.preventDefault());
    link.dispatchEvent(
      new MouseEvent('click', { ctrlKey: true, cancelable: true })
    );
    expect(sessionStorage.getItem('preloop.agent-page.return')).to.equal(null);
  });

  it('keeps the active key panel mounted across tabs and clears it on scope loss', async () => {
    const el = await mount('?tab=access&range=last-7#agent');
    const card = $(el, 'agent-credentials-card');
    expect(card).to.exist;
    const link = $(el, '[data-tab="activity"]')!;
    expect(link.getAttribute('href')).to.contain('range=last-7#agent');
    link.click();
    await el.updateComplete;
    expect($(el, 'agent-credentials-card')).to.equal(card);
    expect($(el, '[data-credentials-tab]')!.hidden).to.be.true;
    currentConsoleSession()!.cache.dispose();
    await el.updateComplete;
    expect($(el, 'agent-credentials-card')).to.equal(null);
    expect($(el, '[data-testid="agent-facts"]')).to.equal(null);
  });

  it('changes all six totals with the range', async () => {
    const el = await mount();
    await waitUntil(() => !$(el, '[data-testid="agent-facts"] sl-skeleton'));
    const select = $<HTMLSelectElement>(el, '[data-testid="agent-range"]')!;
    select.value = 'last-90';
    select.dispatchEvent(new Event('change'));
    await waitUntil(
      () => new URL(location.href).searchParams.get('range') === 'last-90'
    );
    const ninety = Date.now() - 90 * 864e5;
    const read = (fragment: string) =>
      world.requests.filter((r) => r.url.includes(fragment)).pop()!.url;
    const start = (url: string) =>
      Date.parse(new URL(url, location.origin).searchParams.get('start_date')!);
    await waitUntil(
      () => Math.abs(start(read('/activity')) - ninety) < 120_000
    );
    await waitUntil(
      () => Math.abs(start(read('include=aggregate')) - ninety) < 120_000
    );
  });

  it('offers Talk to the newest session only with control, and no primary without', async () => {
    const el = await mount('?status=ended');
    await waitUntil(() => $(el, '[data-testid="agent-talk"]'));
    expect($(el, '[data-testid="agent-talk"]')!.getAttribute('href')).to.equal(
      '/console/sessions/s-1?mode=live&compose=1'
    );
    expect($$(el, '.ap-primary').length).to.equal(1);

    world.newest = [
      sessionRow('s-1', {
        control: {
          ...(sessionRow('s-1').control as Json),
          delivery: 'blocked',
        },
      }),
    ];
    $(el, '[data-testid="agent-talk"]')!.click();
    await waitUntil(() => $(el, '[data-page-notice]'));
    expect(el.shadowRoot!.activeElement).to.equal($(el, '[data-page-notice]'));
    expect(location.pathname).to.equal('/console/agents/agent-1');
    expect($(el, '[data-testid="agent-talk"]')).to.equal(null);
    expect($$(el, '.ap-primary').length).to.equal(0);
  });

  it('keeps Talk for an offline agent so Live can explain', async () => {
    world.newest = [
      sessionRow('s-1', {
        control: {
          ...(sessionRow('s-1').control as Json),
          delivery: 'blocked',
          offline_reason: 'offline',
        },
      }),
    ];
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-talk"]'));
  });

  it('shows no Talk for a shared read-only agent', async () => {
    world.agent = agent({
      is_shared: true,
      read_only: true,
      owner_name: 'Example Org',
    });
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-talk-window"]'));
    expect($(el, '[data-testid="agent-talk"]')).to.equal(null);
    expect(
      $(el, '[data-testid="agent-header-facts"]')!.textContent!.replace(
        /\s+/g,
        ' '
      )
    ).to.contain('read only');
  });

  it('opens and reuses session windows, falls back to a tab, and leaves phones to the link', async () => {
    const el = await mount();
    await waitUntil(
      () => $$(el, '[data-testid="agent-session"] .ap-window').length === 2
    );
    const popup = {
      closed: false,
      focus: sinon.spy(),
      location: { href: 'about:blank' },
    };
    const open = sinon.stub(window, 'open').returns(popup as unknown as Window);
    const [one, two] = $$(el, '[data-testid="agent-session"] .ap-window');
    one!.click();
    one!.click();
    expect(open.callCount).to.equal(1);
    expect(open.firstCall.args[1]).to.equal('preloop-session-acct-1-s-1');
    expect(String(open.firstCall.args[0])).to.contain('window=1');
    two!.click();
    expect(open.callCount).to.equal(2);
    expect(open.secondCall.args[1]).to.equal('preloop-session-acct-1-s-2');

    // The window beside Talk targets the newest session with the composer.
    open.resetHistory();
    resetSessionWindowsForTests();
    $(el, '[data-testid="agent-talk-window"]')!.click();
    expect(String(open.firstCall.args[0])).to.contain(
      '/console/sessions/s-1?window=1&mode=live&compose=1'
    );

    // Blocked popup: a tab opens instead and the page says so.
    open.reset();
    resetSessionWindowsForTests();
    open.onFirstCall().returns(null);
    open.onSecondCall().returns(popup as unknown as Window);
    $$(el, '[data-testid="agent-session"] .ap-window')[1]!.click();
    await el.updateComplete;
    const activity = $(el, 'agent-page-activity') as HTMLElement & {
      updateComplete: Promise<unknown>;
    };
    await activity.updateComplete;
    expect(activity.textContent).to.contain('opened in a new tab');

    // Phone: the ordinary link opens the session full screen here.
    open.reset();
    resetSessionWindowsForTests();
    const media = sinon
      .stub(window, 'matchMedia')
      .returns({ matches: true } as MediaQueryList);
    const event = new MouseEvent('click', { bubbles: true, cancelable: true });
    const link = $$(el, '[data-testid="agent-session"] .ap-window')[0]!;
    link.addEventListener('click', (e) => e.preventDefault(), { once: true });
    link.dispatchEvent(event);
    expect(open.called).to.equal(false);
    media.restore();
  });

  it('translates every old tab value and opens More panels', async () => {
    const expected: Record<string, string> = {
      sessions: 'Activity',
      tools: 'Rules',
      models: 'Cost',
      credentials: 'Access',
      extensions: 'Extensions',
      access: 'Access',
      rules: 'Rules',
      cost: 'Cost',
    };
    for (const [value, label] of Object.entries(expected)) {
      const el = await mount('?tab=' + value);
      expect(
        $(el, '[role="tab"][aria-selected="true"]')!.textContent!.trim(),
        value
      ).to.equal(label);
      el.remove();
    }
    world.agent = agent({ tags: { compute: 'ssh', vnc: 'true' } });
    currentConsoleSession()!.cache.invalidate();
    for (const panel of PANELS) {
      const el = await mount('?tab=' + panel);
      await waitUntil(() => $(el, '.ap-panel-head h2'), panel);
      expect($(el, '[role="tab"][aria-selected="true"]'), panel).to.equal(null);
      el.remove();
    }
  });

  it('opens Activity for a panel the agent does not support', async () => {
    const el = await mount('?tab=desktop');
    expect($(el, '.ap-panel-head')).to.equal(null);
    expect(
      $(el, '[role="tab"][aria-selected="true"]')!.textContent!.trim()
    ).to.equal('Activity');
  });

  it('tells the frame once when its title is ready', async () => {
    const events: Event[] = [];
    const listen = (event: Event) => events.push(event);
    document.addEventListener('console-view-heading-ready', listen);
    try {
      const el = await mount();
      await el.updateComplete;
      el.requestUpdate();
      await el.updateComplete;
      expect(events).to.have.length(1);
      expect(events[0]!.composed).to.equal(true);
    } finally {
      document.removeEventListener('console-view-heading-ready', listen);
    }
  });

  it('lands on the panel title when More opens Identity and tags', async () => {
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-more"]'));
    $(el, 'sl-dropdown')!.dispatchEvent(
      new CustomEvent('sl-select', { detail: { item: { value: 'identity' } } })
    );
    await waitUntil(
      () => el.shadowRoot!.activeElement === $(el, '[data-panel-heading]'),
      'panel title focus'
    );
    expect($(el, '[data-panel-heading]')!.textContent).to.contain(
      'Identity and tags'
    );
  });

  it('opens Notes from More and returns to Activity', async () => {
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-more"]'));
    const menu = $(el, 'sl-dropdown')!;
    const notes = menu.querySelector<HTMLElement>(
      'sl-menu-item[value="panel:notes"]'
    );
    expect(notes, 'Notes item').to.exist;
    menu.dispatchEvent(
      new CustomEvent('sl-select', {
        detail: { item: { value: 'panel:notes' } },
      })
    );
    await waitUntil(() => $(el, 'agent-notes-tab'));
    expect(new URL(location.href).searchParams.get('tab')).to.equal('notes');
    ($(el, '.ap-panel-head button') as HTMLButtonElement).click();
    await el.updateComplete;
    expect(
      $(el, '[role="tab"][aria-selected="true"]')!.textContent!.trim()
    ).to.equal('Activity');
    // Back returns to More, the control that opened the panel.
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement === $(el, '[data-testid="agent-more"]'),
      'More focus after Back'
    );
  });

  it('raises no late page error when Notes closes before its box renders', async () => {
    const errors: unknown[] = [];
    const onError = (event: ErrorEvent) => errors.push(event.error);
    const onRejection = (event: PromiseRejectionEvent) =>
      errors.push(event.reason);
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);
    // Hold the live-session read so the person leaves while the box waits.
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).includes('/operator-notes/session-targets')) {
          await held;
          return new Response(JSON.stringify({ sessions: [], total: 0 }), {
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return route(input, init);
      }
    );
    const openNotes = (el: AgentDetailView) =>
      $(el, '[data-testid="agent-more"]')!
        .closest('sl-dropdown')!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: 'panel:notes' } },
          })
        );
    try {
      const el = await mount();
      await waitUntil(() => $(el, '[data-testid="agent-more"]'));
      openNotes(el);
      await waitUntil(() => $(el, 'agent-notes-tab'), 'notes open');
      ($(el, '.ap-panel-head button') as HTMLButtonElement).click();
      await el.updateComplete;
      expect($(el, 'agent-notes-tab')).to.equal(null);
      release();
      await new Promise((resolve) => setTimeout(resolve, 100));
      expect(errors).to.deep.equal([]);
      // Activity keeps the page; nothing inside the closed tab took focus.
      expect(
        $(el, '[role="tab"][aria-selected="true"]')!.textContent!.trim()
      ).to.equal('Activity');

      // Opened and kept, focus lands on the box once the read settles.
      openNotes(el);
      await waitUntil(
        () =>
          $(el, 'agent-notes-tab')?.shadowRoot?.activeElement?.tagName ===
          'OPERATOR-NOTE-COMPOSER',
        'composer focus'
      );
      expect(errors).to.deep.equal([]);
    } finally {
      release();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }
  });

  describe('changing the owner', () => {
    const REV = 'b'.repeat(64);
    const NEXT = 'c'.repeat(64);
    const respond = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    const view = (outcome: string) => ({
      outcome,
      scope: 'saved',
      controlling: null,
      stages: [],
      assignments: [],
      credential: {},
      approval_route: null,
      unknowns: [],
    });
    let patches: Record<string, unknown>[];
    let previews: Record<string, unknown>[];

    async function openOwner(access: () => Response): Promise<AgentDetailView> {
      patches = [];
      previews = [];
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          const method = (init?.method || 'GET').toUpperCase();
          if (url.endsWith('/agents/agent-1/access') && method === 'GET')
            return access();
          if (url.endsWith('/agents/agent-1/access/preview')) {
            previews.push(JSON.parse(String(init!.body)));
            return respond({
              agent_id: 'agent-1',
              owner_user_id: 'user-2',
              revision: NEXT,
              samples: [
                {
                  tool_id: 'srv/read_customer',
                  reason: 'read',
                  before: view('allowed'),
                  preview: view('blocked'),
                },
              ],
            });
          }
          if (url.endsWith('/agents/agent-1') && method === 'PATCH') {
            patches.push(JSON.parse(String(init!.body)));
            return respond(world.agent);
          }
          return route(input, init);
        }
      );
      const el = await mount();
      const host = el as unknown as {
        availableUsers: { id: string; username: string; email: string }[];
        promptChangeOwner(): void;
      };
      host.availableUsers = [
        { id: 'user-2', username: 'jane', email: 'jane@example.com' },
      ];
      host.promptChangeOwner();
      await waitUntil(
        () =>
          $(el, '[data-owner-review]') &&
          !$(el, '[data-owner-review][aria-busy]'),
        'owner review'
      );
      return el;
    }

    it('compares saved access and sends the reviewed revision', async () => {
      const el = await openOwner(() =>
        respond({ agent_id: 'agent-1', owner_user_id: 'user-1', revision: REV })
      );
      expect(previews[0]).to.deep.equal({
        revision: REV,
        owner_user_id: 'user-2',
      });
      const text = $(el, '[data-owner-review]')!.textContent!;
      expect(text).to.contain('read_customer');
      expect(text).to.match(/Saved\s+Allowed\s+·\s+Proposed\s+Refused/);
      ($(el, '[data-owner-confirm]') as HTMLElement).click();
      await waitUntil(() => patches.length === 1, 'saved');
      expect(patches[0]).to.deep.equal({
        owner_user_id: 'user-2',
        access_revision: NEXT,
      });
    });

    it('writes nothing when the change is cancelled', async () => {
      const el = await openOwner(() =>
        respond({ agent_id: 'agent-1', owner_user_id: 'user-1', revision: REV })
      );
      const cancel = [
        ...el.shadowRoot!.querySelectorAll<HTMLElement>(
          '.owner-dialog [slot="footer"] sl-button'
        ),
      ].find((b) => b.textContent!.trim() === 'Cancel')!;
      cancel.click();
      await el.updateComplete;
      expect($(el, '[data-owner-review]')).to.equal(null);
      expect(patches).to.have.length(0);
    });

    it('returns focus to More when the dialog closes', async () => {
      const el = await openOwner(() =>
        respond({ agent_id: 'agent-1', owner_user_id: 'user-1', revision: REV })
      );
      // Focus inside the closing dialog is lost when it hides.
      (document.activeElement as HTMLElement | null)?.blur();
      $(el, '.owner-dialog')!.dispatchEvent(new CustomEvent('sl-after-hide'));
      await waitUntil(
        () =>
          el.shadowRoot!.activeElement === $(el, '[data-testid="agent-more"]'),
        'More focus after Escape'
      );
    });

    it('says what is unknown when the comparison is not permitted', async () => {
      const el = await openOwner(() => respond({ detail: 'no' }, 403));
      expect($(el, '[data-owner-review]')!.textContent).to.contain(
        'Cannot tell yet how access changes.'
      );
      expect(previews).to.have.length(0);
      ($(el, '[data-owner-confirm]') as HTMLElement).click();
      await waitUntil(() => patches.length === 1, 'saved');
      expect(patches[0]).to.deep.equal({ owner_user_id: 'user-2' });
    });
    it('keeps the dialog and reviews again when the save is stale', async () => {
      const el = await openOwner(() =>
        respond({ agent_id: 'agent-1', owner_user_id: 'user-1', revision: REV })
      );
      let stale = true;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          const method = (init?.method || 'GET').toUpperCase();
          if (url.endsWith('/agents/agent-1') && method === 'PATCH') {
            patches.push(JSON.parse(String(init!.body)));
            if (stale) {
              stale = false;
              return respond({ detail: 'Access changed.' }, 409);
            }
            return respond(world.agent);
          }
          if (url.endsWith('/agents/agent-1/access') && method === 'GET')
            return respond({
              agent_id: 'agent-1',
              owner_user_id: 'user-1',
              revision: REV,
            });
          if (url.endsWith('/agents/agent-1/access/preview')) {
            previews.push(JSON.parse(String(init!.body)));
            return respond({
              agent_id: 'agent-1',
              owner_user_id: 'user-2',
              revision: NEXT,
              samples: [],
            });
          }
          return route(input, init);
        }
      );
      ($(el, '[data-owner-confirm]') as HTMLElement).click();
      await waitUntil(
        () => $(el, '[data-owner-save-error]'),
        'conflict explained'
      );
      expect($(el, '[data-owner-save-error]')!.textContent).to.contain(
        'Access changed since you reviewed it.'
      );
      expect($(el, '[data-agent-error]')).to.equal(null);
      expect(
        (el as unknown as { changeOwnerDialogOpen: boolean })
          .changeOwnerDialogOpen
      ).to.equal(true);
      expect(previews.length).to.be.greaterThan(1);
      await waitUntil(
        () => !$(el, '[data-owner-confirm]')!.hasAttribute('disabled'),
        'confirm ready'
      );
      ($(el, '[data-owner-confirm]') as HTMLElement).click();
      await waitUntil(() => patches.length === 2, 'saved again');
      expect(patches[1]).to.deep.equal({
        owner_user_id: 'user-2',
        access_revision: NEXT,
      });
    });
  });

  for (const consoleName of ['new', 'classic'])
    it(`says why private servers are refused and lets the owner confirm in the ${consoleName} console`, async () => {
      setNewConsoleForTest(consoleName === 'new');
      const reason = 'Preloop has no record that you were signed in.';
      let posts = 0;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url.endsWith('/agents/agent-1/private-servers')) {
            posts++;
            return posts === 1
              ? Response.json({ detail: 'Try again.' }, { status: 409 })
              : Response.json({ available: true, can_confirm: false });
          }
          const response = await route(input, init);
          if (!/\/agents\/agent-1(\?|$)/.test(url)) return response;
          return Response.json({
            ...(await response.json()),
            private_servers: { available: false, reason, can_confirm: true },
          });
        }
      );
      const selector = '[data-testid="private-servers"]';
      const el = await mount('?tab=rules', selector);
      const row = () => $(el, selector);
      expect(row()!.textContent).to.contain(reason);
      expect(row()!.closest('details'), 'always in view').to.equal(null);
      (row()!.querySelector('sl-button') as HTMLElement).click();
      await waitUntil(() => row()!.querySelector('[role="alert"]'), 'refusal');
      expect(row()!.textContent).to.contain('Try again.');
      (row()!.querySelector('sl-button') as HTMLElement).click();
      await waitUntil(
        () => row()!.textContent!.includes('This agent can use them.'),
        'confirmed'
      );
      expect(row()!.querySelector('sl-button')).to.equal(null);
      expect(posts).to.equal(2);
    });

  describe('changing who may start a session', () => {
    const REV = 'd'.repeat(64);
    const respond = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    let patches: Record<string, unknown>[];
    let reads: number;

    async function openRules(
      access: () => Response,
      patch: () => Response = () => respond(world.agent)
    ): Promise<AgentDetailView> {
      patches = [];
      reads = 0;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          const method = (init?.method || 'GET').toUpperCase();
          if (url.endsWith('/agents/agent-1/access') && method === 'GET') {
            reads++;
            return access();
          }
          if (url.endsWith('/agents/agent-1') && method === 'PATCH') {
            patches.push(JSON.parse(String(init!.body)));
            return patch();
          }
          return route(input, init);
        }
      );
      const el = await mount('?tab=rules');
      (el as unknown as { currentUserId: string }).currentUserId = 'user-1';
      await waitUntil(
        () =>
          $(
            el,
            '[data-testid="session-consent"] owner-consent-control'
          )?.shadowRoot?.querySelector('sl-select'),
        'editable consent'
      );
      return el;
    }

    function choose(el: AgentDetailView, value: string): void {
      $(
        el,
        '[data-testid="session-consent"] owner-consent-control'
      )!.dispatchEvent(
        new CustomEvent('consent-change', {
          detail: { value },
          bubbles: true,
          composed: true,
        })
      );
    }

    const saved = () =>
      respond({ agent_id: 'agent-1', owner_user_id: 'user-1', revision: REV });

    it('waits for Save and sends the reviewed revision', async () => {
      const el = await openRules(saved);
      choose(el, 'never');
      await waitUntil(
        () =>
          $(el, '[data-consent-save]') &&
          !$(el, '[data-consent-save]')!.hasAttribute('disabled'),
        'review ready'
      );
      expect(patches).to.have.length(0);
      expect($(el, '[data-consent-review]')!.textContent).to.match(
        /Saved .+ · Proposed /
      );
      ($(el, '[data-consent-save]') as HTMLElement).click();
      await waitUntil(() => patches.length === 1, 'saved');
      expect(patches[0]).to.deep.equal({
        others_may_start_sessions: 'never',
        access_revision: REV,
      });
    });

    it('discards the edit on Cancel without a write', async () => {
      const el = await openRules(saved);
      choose(el, 'never');
      await waitUntil(() => $(el, '[data-consent-cancel]'), 'review');
      ($(el, '[data-consent-cancel]') as HTMLElement).click();
      await el.updateComplete;
      expect($(el, '[data-consent-review]')).to.equal(null);
      const control = $(
        el,
        '[data-testid="session-consent"] owner-consent-control'
      ) as HTMLElement & { value: string };
      expect(control.value).to.equal(
        (world.agent.others_may_start_sessions as string) ?? 'ask_me'
      );
      expect(patches).to.have.length(0);
    });

    it('reads the revision again after a conflict and keeps the edit', async () => {
      let conflict = true;
      const el = await openRules(saved, () => {
        if (conflict) {
          conflict = false;
          return respond({ detail: 'Access changed.' }, 409);
        }
        return respond(world.agent);
      });
      choose(el, 'never');
      await waitUntil(
        () =>
          $(el, '[data-consent-save]') &&
          !$(el, '[data-consent-save]')!.hasAttribute('disabled'),
        'review ready'
      );
      ($(el, '[data-consent-save]') as HTMLElement).click();
      await waitUntil(
        () =>
          $(el, '[data-consent-review] [role="alert"]')?.textContent?.includes(
            'Access changed since you reviewed it.'
          ),
        'conflict explained'
      );
      expect(reads).to.equal(2);
      expect($(el, '[data-agent-error]')).to.equal(null);
      await waitUntil(
        () => !$(el, '[data-consent-save]')!.hasAttribute('disabled'),
        'save ready'
      );
      ($(el, '[data-consent-save]') as HTMLElement).click();
      await waitUntil(() => patches.length === 2, 'saved');
      expect(patches[1]).to.deep.equal({
        others_may_start_sessions: 'never',
        access_revision: REV,
      });
    });

    it('saves as before when the revision cannot be read', async () => {
      const el = await openRules(() => respond({ detail: 'no' }, 403));
      choose(el, 'never');
      await waitUntil(
        () =>
          $(el, '[data-consent-save]') &&
          !$(el, '[data-consent-save]')!.hasAttribute('disabled'),
        'review ready'
      );
      expect($(el, '[data-consent-review]')!.textContent).to.contain(
        'Cannot tell yet'
      );
      ($(el, '[data-consent-save]') as HTMLElement).click();
      await waitUntil(() => patches.length === 1, 'saved');
      expect(patches[0]).to.deep.equal({ others_may_start_sessions: 'never' });
    });
  });

  it('resumes a waiting CLI setup in Onboard agents for a manager only', async () => {
    const el = await mount();
    const view = el as unknown as {
      agent: Record<string, unknown>;
      canManageAgents: boolean;
      renderManualSetup(): unknown;
    };
    view.agent = {
      ...view.agent,
      onboarding_state: 'waiting_for_local_config',
      read_only: false,
      is_shared: false,
    };
    const link = (): HTMLAnchorElement | null => {
      const host = document.createElement('div');
      litRender(html`${view.renderManualSetup()}`, host);
      return host.querySelector('[data-onboard-resume]');
    };
    view.canManageAgents = false;
    expect(link(), 'no manage permission').to.equal(null);
    view.canManageAgents = true;
    const href = new URL(link()!.href);
    expect(href.pathname).to.equal('/console/agents');
    expect(Object.fromEntries(href.searchParams)).to.deep.equal({
      dialog: 'onboard',
      source: 'cli',
      step: '2',
      agent: 'agent-1',
    });
    // The old manual setup stays beside the link.
    const host = document.createElement('div');
    litRender(html`${view.renderManualSetup()}`, host);
    expect(host.querySelector('agent-manual-setup')).to.exist;
    view.agent = { ...view.agent, read_only: true };
    expect(link(), 'read-only').to.equal(null);
    view.agent = {
      ...view.agent,
      read_only: false,
      onboarding_state: 'fully_onboarded',
    };
    expect(link(), 'set up').to.equal(null);
    setConsoleSession(null);
    view.agent = {
      ...view.agent,
      onboarding_state: 'waiting_for_local_config',
    };
    expect(link(), 'switch off').to.equal(null);
  });

  it('requires both grants for a direct agent rule link', async () => {
    const permissions = currentConsoleSession()!.permissions!;
    permissions.push('manage_own_agents', 'manage_tools');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).endsWith('/account/governance-defaults'))
          return json({ defaults: { native_tool_approvals: 'off' } });
        if (
          /\/(tools|approval-routes|ai-models|mcp-servers)(\?.*)?$/.test(
            String(input)
          )
        )
          return json([]);
        return route(input, init);
      }
    );
    const el = await mount('?tab=rules');
    const link = () => $(el, 'a[href*="rules/edit?agent_id="]');
    await waitUntil(() => $(el, 'a[href="/console/tools/native"]'));
    expect(link()).not.to.exist;
    permissions.push('manage_policies');
    el.requestUpdate();
    await el.updateComplete;
    expect(link()).to.exist;
  });

  it('states the tool set on Rules, and says when it cannot be read', async () => {
    const permissions = currentConsoleSession()!.permissions!;
    permissions.push('manage_own_agents', 'manage_tools');
    world.agent = agent({ tool_set_id: 'set-1', tool_set_name: 'Lookup only' });
    world.limit = {
      tool_limit: {
        sets: ['Lookup only'],
        tools: [{ server_id: null, name: 'search', decision: 'allow' }],
      },
      tool_limit_unknown: false,
    };
    const text = (el: AgentDetailView) =>
      $(el, '[data-testid="tool-limit"]')!.textContent!.replace(/\s+/g, ' ');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).endsWith('/account/governance-defaults'))
          return json({ defaults: { native_tool_approvals: 'off' } });
        if (
          /\/(tools|approval-routes|ai-models|mcp-servers)(\?.*)?$/.test(
            String(input)
          )
        )
          return json([]);
        return route(input, init);
      }
    );
    let el = await mount('?tab=rules');
    await waitUntil(() => $(el, '[data-testid="tool-limit"]'));
    expect(text(el)).to.contain('Limited to Lookup only.');
    expect(
      ($(el, 'tools-editor-component') as unknown as Json).toolLimit
    ).to.deep.equal(world.limit.tool_limit);
    expect($(el, '[data-testid="agent-rules-link"]')!.textContent).to.match(
      /own\s+rules/
    );
    world.limit = { tool_limit: null, tool_limit_unknown: true };
    el = await mount('?tab=rules');
    await waitUntil(() => $(el, '[data-testid="tool-limit"]'));
    expect(text(el)).to.contain('Cannot tell yet');
  });

  it('keeps Cursor guidance in Rules and More', async () => {
    world.agent = agent({
      agent_kind: 'cursor',
      session_source_type: 'cursor',
    });
    const el = await mount('?tab=rules');
    await waitUntil(() => $(el, '[data-cursor-runner-route]'));
    expect($(el, 'sl-menu-item[value="cursor-flow"]')).to.exist;
  });

  it('sends an old session link to Live instead of an embedded viewer', async () => {
    const element = document.createElement(
      'agent-detail-view'
    ) as AgentDetailView;
    const pops: string[] = [];
    const onPop = () => pops.push(location.pathname + location.search);
    window.addEventListener('popstate', onPop);
    element.onBeforeEnter({
      params: { agentId: 'agent-1' },
      search: '?session=s-9',
    });
    window.removeEventListener('popstate', onPop);
    expect(pops).to.deep.equal(['/console/sessions/s-9?mode=live']);
  });

  it('ignores a slow answer for the previous agent', async () => {
    let release!: (value: Response) => void;
    world.activity = () =>
      new Promise<Response>((resolve) => (release = resolve));
    const el = await mount();
    world.activity = defaultWorld().activity;
    el.onBeforeEnter({ params: { agentId: 'agent-2' }, search: '' });
    await waitUntil(() => $(el, 'h1')?.textContent?.includes('Second Agent'));
    await waitUntil(() => !$(el, '[data-testid="agent-facts"] sl-skeleton'));
    release(
      json({
        totals: { tool_calls: 1, held: 1, denied: 1, last_seen: null },
        cases: [],
        cases_visible: true,
        next_cursor: null,
      })
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect($(el, '[data-testid="agent-facts"]')!.textContent).to.contain('742');
  });

  it('shows why a case was denied', async () => {
    const activity = world.activity as Json;
    world.activity = {
      ...activity,
      cases: [
        {
          ...(activity.cases as Json[])[0],
          status: 'declined',
          denial_reason: 'Use the test account',
        },
      ],
    };
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-case-reason"]'));
    expect($(el, '[data-testid="agent-case-reason"]')!.textContent).to.equal(
      'Reason: “Use the test account”'
    );
  });

  it('asks for no notes when the person may not read them', async () => {
    setConsoleSession({
      enabled: true,
      permissions: ['view_agents', 'view_approvals'],
      cache: new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p3',
        effectivePerson: 'p3',
        accessRevision: '3',
      }),
    });
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-case"]'));
    const asked = () =>
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => String(call.args[0]).includes('/operator-notes'));
    expect(asked()).to.equal(false);
  });

  it('says when cases are not visible and when there are none', async () => {
    world.activity = {
      totals: { tool_calls: 0, held: 0, denied: 0, last_seen: null },
      cases: [],
      cases_visible: false,
      next_cursor: null,
    };
    let el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-cases-no-access"]'));
    el.remove();
    invalidateApiCaches();
    setConsoleSession({
      enabled: true,
      permissions: ['view_agents', 'view_approvals'],
      cache: new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p2',
        effectivePerson: 'p2',
        accessRevision: '2',
      }),
    });
    world.activity = { ...(world.activity as Json), cases_visible: true };
    el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-cases-empty"]'));
    expect($(el, '[data-testid="agent-cases-empty"]')!.textContent).to.contain(
      'No calls that needed a decision in this range.'
    );
    el.remove();
    invalidateApiCaches();
    world.activity = {
      ...(world.activity as Json),
      totals: { tool_calls: 7, held: 0, denied: 0, last_seen: null },
    };
    el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-cases-empty"]'));
    expect($(el, '[data-testid="agent-cases-empty"]')!.textContent).to.contain(
      'No call needed a decision in this range. Tool calls: 7'
    );
  });

  it('returns focus to the session link that was followed', async () => {
    sessionStorage.setItem(
      'preloop.agent-page.return',
      JSON.stringify({ agentId: 'agent-1', key: 'session:s-2' })
    );
    const el = await mount();
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement?.getAttribute('data-return-key') ===
        'session:s-2',
      'focus',
      { timeout: 3000 }
    );
  });

  it('moves between tabs with the arrow keys', async () => {
    const el = await mount();
    const first = $(el, '[role="tab"][data-tab="activity"]')!;
    first.focus();
    first.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await el.updateComplete;
    await waitUntil(
      () => el.shadowRoot!.activeElement?.getAttribute('data-tab') === 'access'
    );
    expect(new URL(location.href).searchParams.get('tab')).to.equal('access');
    el.shadowRoot!.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'End', bubbles: true })
    );
    await waitUntil(
      () =>
        el.shadowRoot!.activeElement?.getAttribute('data-tab') === 'extensions'
    );
  });

  it('holds the room of the price, so cases stay where they are', async () => {
    const el = await mount();
    await waitUntil(() => !$(el, '[data-testid="agent-facts"] sl-skeleton'));
    const strip = $(el, '[data-testid="agent-facts"]')!;
    const height = () => strip.getBoundingClientRect().height;
    const full = height();
    const cost = strip.querySelector('.ap-fact.cost')!;
    const note = document.createElement('small');
    note.innerHTML = 'plus subscription,<br />about $40 at list price';
    cost.querySelector('small')?.remove();
    cost.querySelector('dd')!.append(note);
    expect(height()).to.be.closeTo(full, 1);
    cost.querySelector('dd')!.replaceChildren();
    expect(height()).to.be.closeTo(full, 1);
  });

  it('opens Cost with the governance the header already read', async () => {
    const reads = () =>
      world.requests.filter(({ url }) => /agents\/[^/]+\/governance/.test(url))
        .length;
    const el = await mount();
    await waitUntil(() => $(el, '[data-testid="agent-rules-link"]'));
    expect(reads()).to.equal(1);
    $(el, '[data-tab="cost"]')!.click();
    await waitUntil(() => $(el, '[data-testid="agent-cost"]'));
    // The editor reads go out together, so the others show it has asked.
    await waitUntil(() =>
      world.requests.some(({ url }) => url.endsWith('/governance-defaults'))
    );
    await el.updateComplete;
    expect(reads()).to.equal(1);
  });

  describe('the first load', () => {
    const asked = (part: string): number =>
      world.requests.filter(({ url }) => url.includes(part)).length;

    it('reads its own parts first and the header counts after them', async () => {
      const activity = Promise.withResolvers<Response>();
      const value = world.activity;
      world.activity = () => activity.promise;
      const el = await mount();
      await waitUntil(() => asked('/sessions/query'));
      await new Promise((resolve) => setTimeout(resolve, 60));
      expect(asked('/governance')).to.equal(0);
      expect(asked('/credentials')).to.equal(0);
      // Not read yet is not "0 connections".
      expect($(el, '[data-testid="agent-connections-link"]')).to.equal(null);
      expect($(el, '[data-testid="agent-rules-link"]')).to.equal(null);
      // Their place is held, so nothing in the line moves when they come.
      const facts = $(el, '[data-testid="agent-header-facts"]')!;
      const right = (): number =>
        [...facts.children].at(-1)!.getBoundingClientRect().right;
      const [before, height] = [right(), facts.offsetHeight];
      activity.resolve(json(value));
      await waitUntil(() => $(el, '[data-testid="agent-rules-link"]'));
      expect($(el, '.ap-hold')).to.equal(null);
      expect(right()).to.be.closeTo(before, 20);
      expect(facts.offsetHeight).to.equal(height);
      expect($(el, '[data-testid="agent-connections-link"]')).to.exist;
    });

    it('shows the cases while the counts are still being read', async () => {
      const facts = Promise.withResolvers<Response>();
      const value = world.activity as Json;
      world.activity = () =>
        world.requests.at(-1)!.url.includes('parts=facts')
          ? facts.promise
          : Promise.resolve(
              json({ ...value, totals: { sessions: null }, parts: ['cases'] })
            );
      const el = await mount();
      const list = () => $(el, 'agent-page-activity')!.textContent!;
      await waitUntil(() => list().includes('Read a customer record'));
      const strip = () => $(el, '[data-testid="agent-facts"]')!;
      await waitUntil(() => strip().textContent!.includes('$'));
      // Not known yet is a placeholder, never a dash or a zero.
      expect(strip().querySelectorAll('sl-skeleton').length).to.equal(5);
      expect(strip().textContent).not.to.match(/—|\b0\b/);
      facts.resolve(json({ ...value, cases: [], parts: ['facts'] }));
      await waitUntil(() => !strip().querySelector('sl-skeleton'));
      expect(strip().textContent).to.contain('742');
      expect(list()).to.contain('Read a customer record');
      expect(
        world.requests.filter((r) => r.url.includes('/activity')).length
      ).to.equal(2);
    });

    for (const failing of ['facts', 'cases'])
      it(`keeps the other part when only the ${failing} fail`, async () => {
        const value = world.activity as Json;
        world.activity = async () =>
          world.requests.at(-1)!.url.includes('parts=' + failing)
            ? json({ detail: 'busy' }, 500)
            : json(value);
        const el = await mount();
        const strip = () => $(el, '[data-testid="agent-facts"]')!;
        const list = () => $(el, 'agent-page-activity')!.textContent!;
        await waitUntil(() =>
          failing === 'facts'
            ? strip().querySelector('[title="Could not load"]')
            : list().includes('Could not load')
        );
        await waitUntil(() =>
          failing === 'facts'
            ? list().includes('Read a customer record')
            : strip().textContent!.includes('742')
        );
      });

    it('holds the place of the five cases it is about to show', async () => {
      const waiting = Promise.withResolvers<Response>();
      const value = world.activity;
      world.activity = () => waiting.promise;
      const el = await mount();
      await waitUntil(() => $(el, 'agent-page-activity li.ap-row'));
      expect(
        el.renderRoot.querySelectorAll(
          'agent-page-activity li.ap-row[aria-hidden="true"]'
        ).length
      ).to.be.at.least(5);
      waiting.resolve(json(value));
    });

    it('takes the newest session from the list it reads anyway', async () => {
      const el = await mount();
      await waitUntil(() => $(el, '[data-testid="agent-talk"]'));
      await waitUntil(() => $(el, '[data-testid="agent-rules-link"]'));
      expect(
        world.requests
          .filter(({ url }) => url.includes('/sessions/query'))
          .map(({ body }) => body?.limit)
      ).to.deep.equal([5]);
    });

    it('asks for the newest session when the range shows none', async () => {
      world.sessions = () => [];
      const el = await mount();
      await waitUntil(() => $(el, '[data-testid="agent-talk"]'));
      expect(
        world.requests
          .filter(({ url }) => url.includes('/sessions/query'))
          .map(({ body }) => body?.limit)
      ).to.deep.equal([5, 1]);
    });

    it('reads the people only for the Change owner dialog', async () => {
      const el = await mount();
      await waitUntil(() => $(el, '[data-testid="agent-rules-link"]'));
      expect(asked('/users')).to.equal(1); // the profile, /auth/users/me
      const users = Promise.withResolvers<Response>();
      fetchStub.callsFake(async (input: RequestInfo | URL, init) =>
        String(input).endsWith('/api/v1/users')
          ? users.promise
          : route(input, init)
      );
      const host = el as unknown as { promptChangeOwner(): Promise<void> };
      const opened = host.promptChangeOwner();
      await el.updateComplete;
      const select = () =>
        $(el, 'sl-dialog[label="Change Owner"] sl-select') as HTMLElement & {
          disabled: boolean;
          placeholder: string;
          value: string;
        };
      expect(select().disabled).to.equal(true);
      expect(select().placeholder).to.equal('Loading people…');
      users.resolve(
        json({
          users: [
            { id: 'user-2', username: 'jane', email: 'jane@example.com' },
            {
              id: 'user-1',
              username: 'member-' + 'a'.repeat(32),
              display_name: 'Example owner',
              email: 'o@example.com',
            },
          ],
        })
      );
      await opened;
      await el.updateComplete;
      expect(select().disabled).to.equal(false);
      expect(select().value).to.equal('user-1');
      expect(select().textContent).to.include('Example owner');
      expect(select().textContent).not.to.include('member-');
    });
  });
});
