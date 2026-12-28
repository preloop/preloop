import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  settleConsoleSession,
  setConsoleSession,
} from '../../console-session';
import { Router } from '../../router';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './agents-view.ts';
import type { AgentListRow, AgentsView } from './agents-view';
import { ListTable } from '../../table';
import { invalidateApiCaches, invalidateUserProfileCache } from '../../api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { bulkActionButton, bulkCountText } from '../../utils/test-bulk-bar';

function makeAgent(
  id: string,
  displayName: string,
  sourceType: string
): Record<string, unknown> {
  return {
    id,
    runtime_session_id: `runtime-session-${id}`,
    owner_user_id: null,
    owner_username: null,
    owner_email: null,
    display_name: displayName,
    agent_kind: sourceType,
    session_source_type: sourceType,
    session_source_id: `workspace-${id}`,
    session_reference: `session-${id}`,
    enrolled_via: 'runtime_session_token',
    managed_mcp_servers: ['github', 'jira'],
    lifecycle_state: 'active',
    lifecycle_reason: null,
    lifecycle_updated_at: '2026-03-10T10:00:00Z',
    is_active_now: true,
    turn_state: 'your_turn',
    activity_status: 'active_now',
    last_seen_at: '2026-03-10T10:00:00Z',
    started_at: '2026-03-10T09:00:00Z',
    last_activity_at: '2026-03-10T10:00:00Z',
    ended_at: null,
    total_requests: 3,
    estimated_cost: 0.42,
    latest_model_alias: 'openai/gpt-5',
    latest_provider_name: 'openai',
    last_request_at: '2026-03-10T09:58:00Z',
    mcp_proxy_configured: true,
    model_gateway_configured: true,
    onboarding_state: 'fully_onboarded',
    live_validation_supported: true,
    live_validation_passed: true,
    live_validation_status: 'passed',
    last_validated_at: '2026-03-10T10:01:00Z',
  };
}

/** The list view has no spinner, so wait for the loading placeholder to go. */
async function waitForAgents(el: AgentsView): Promise<void> {
  await waitUntil(
    () =>
      !el.shadowRoot?.querySelector('sl-spinner') &&
      !(el.shadowRoot?.textContent || '').includes('Loading agents…') &&
      !!el.shadowRoot?.querySelector(
        'table.agents-table tbody tr, sl-card.agent-card, .agent-node, .empty-state'
      ),
    'agents finished loading'
  );
  await el.updateComplete;
}

function makeRow(
  overrides: Partial<Omit<AgentListRow, 'spend'>> & {
    spend?: number | AgentListRow['spend'];
  }
): AgentListRow {
  const { spend = 0, ...rest } = overrides;
  return {
    id: 'row',
    isFlow: false,
    name: 'Agent',
    kindLabel: 'Claude Code',
    kind: 'claude_code',
    detailUrl: '/console/agents/row',
    statusLabel: 'Idle',
    statusVariant: 'neutral',
    statusOutline: false,
    owner: '',
    ownerId: null,
    modelLabel: 'direct (not gated)',
    modelTitle: 'direct (not gated)',
    modelId: null,
    modelGated: false,
    requests: 0,
    tokenUsage: null,
    lastSeen: null,
    source: {} as AgentListRow['source'],
    ...rest,
    spend: typeof spend === 'number' ? { kind: 'amount', value: spend } : spend,
  };
}

describe('AgentsView', () => {
  const originalUrl = window.location.href;
  let fetchStub: sinon.SinonStub;
  let agentItems: Array<Record<string, unknown>>;
  let flowItems: Array<Record<string, unknown>>;
  let profilePermissions: string[] | null;
  let defaultFetch: (input: RequestInfo | URL) => Promise<Response>;

  it('shows a hostname alongside a default name but keeps a custom name alone', async () => {
    agentItems = [
      {
        ...makeAgent('default', 'Claude Code on workstation', 'claude_code'),
        name_is_default: true,
        enrollment_hostname: 'workstation.example.com',
      },
      {
        ...makeAgent('custom', 'Test workspace', 'claude_code'),
        name_is_default: false,
        enrollment_hostname: 'other.example.com',
      },
    ];
    const view = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(view);

    const rowText = (id: string) =>
      view.shadowRoot
        ?.querySelector(`a[href="/console/agents/${id}"]`)
        ?.parentElement?.textContent?.replace(/\s+/g, ' ');
    expect(rowText('default')).to.contain('Claude Code · workstation');
    expect(rowText('custom')).to.contain('Test workspace');
    expect(rowText('custom')).not.to.contain('other');
  });

  it('offers one counted inventory entry in every view and retains it when closed', async () => {
    const element = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitForAgents(element);
    await waitUntil(() => (element as any).extensionCount === 74);
    expect(
      fetchStub.getCalls().filter((call) => {
        const url = String(call.args[0]);
        return (
          url.includes('/discovery-extensions?') ||
          url.includes('/extension-approvals')
        );
      })
    ).to.have.length(0);
    let inventory: Element | null = null;
    for (const mode of ['list', 'cards', 'canvas']) {
      (element as any).currentView = mode;
      await element.updateComplete;
      const entries = element.shadowRoot!.querySelectorAll('.extensions-entry');
      expect(entries.length).to.equal(1);
      expect(entries[0].textContent?.replace(/\s+/g, ' ')).to.contain(
        'Extensions (74)'
      );
      (entries[0] as HTMLElement).click();
      await element.updateComplete;
      const current = element.shadowRoot!.querySelector('extension-inventory');
      expect(current).to.exist;
      if (inventory) expect(current).to.equal(inventory);
      inventory = current;
      (element as any).extensionsOpen = false;
      await element.updateComplete;
    }
  });

  it('keeps the inventory entry usable when the count is unavailable', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).includes('/discovery-extensions/count'))
        return new Response('', { status: 503 });
      return defaultFetch(input);
    });
    const element = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitUntil(() => (element as any).extensionCountUnavailable);
    await element.updateComplete;
    const entry = element.shadowRoot!.querySelector(
      '.extensions-entry'
    ) as HTMLElement;
    expect(entry.textContent).to.contain('count unavailable');
    entry.click();
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('extension-inventory')).to.exist;
  });

  it('retains an open inventory on token rotation but clears it on identity change and sign-out', async () => {
    const token = (sub: string, account: string, exp: number): string =>
      `header.${btoa(JSON.stringify({ sub, account_id: account, exp }))}.signature`;
    localStorage.setItem('accessToken', token('jane', 'account-a', 1));
    const element = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitForAgents(element);
    (
      element.shadowRoot!.querySelector('.extensions-entry') as HTMLElement
    ).click();
    await element.updateComplete;
    const inventory = element.shadowRoot!.querySelector('extension-inventory');
    localStorage.setItem('accessToken', token('jane', 'account-a', 2));
    invalidateApiCaches();
    await element.updateComplete;
    expect((element as any).extensionsOpen).to.equal(true);
    expect(element.shadowRoot!.querySelector('extension-inventory')).to.equal(
      inventory
    );
    localStorage.setItem('accessToken', token('jane', 'account-b', 3));
    invalidateApiCaches();
    await element.updateComplete;
    expect((element as any).extensionsOpen).to.equal(false);
    expect(element.shadowRoot!.querySelector('extension-inventory')).to.equal(
      null
    );
    (
      element.shadowRoot!.querySelector('.extensions-entry') as HTMLElement
    ).click();
    await element.updateComplete;
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    await element.updateComplete;
    expect((element as any).extensionsOpen).to.equal(false);
    expect(element.shadowRoot!.querySelector('extension-inventory')).to.equal(
      null
    );
  });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    agentItems = [makeAgent('agent-1', 'Claude Code Workspace', 'claude_code')];
    flowItems = [];
    profilePermissions = null;

    fetchStub = sinon.stub(window, 'fetch');
    defaultFetch = async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/discovery-extensions/count'))
        return new Response(JSON.stringify({ count: 74 }));
      if (url.includes('/agents/discovery-candidates'))
        return new Response(
          JSON.stringify({ items: [], total: 0, truncated: false })
        );
      if (
        url.includes('/agents/discovery-extensions?') ||
        url.includes('/agents/extension-approvals?')
      )
        return new Response(
          JSON.stringify({
            items: [],
            next_cursor: null,
            completeness: 'complete',
          })
        );
      if (url.startsWith('/api/v1/agents')) {
        return new Response(
          JSON.stringify({
            query: null,
            session_source_type: null,
            status: 'all',
            total: agentItems.length,
            limit: 50,
            offset: 0,
            items: agentItems,
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.startsWith('/api/v1/account/gateway-usage/summary')) {
        return new Response(
          JSON.stringify({
            start_date: '2026-02-10T00:00:00Z',
            end_date: '2026-03-10T00:00:00Z',
            token_usage: {
              total_tokens: 10000,
              input_tokens: 8000,
              output_tokens: 2000,
            },
            estimated_cost: 0.5,
            total_requests: 100,
            has_pricing: true,
            requests_by_day: [],
            top_models: [],
            top_agents: [],
            total_agents: 1,
            total_models: 1,
            top_flows: [],
            total_flows: 0,
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.startsWith('/api/v1/auth/users/me')) {
        // The view reads view_cost from the profile when no console session
        // exists; null permissions are an account without RBAC.
        return new Response(
          JSON.stringify({
            id: 'agent-user',
            account_id: 'agent-account',
            permissions: profilePermissions,
          })
        );
      }

      if (url.startsWith('/api/v1/flows')) {
        return new Response(
          JSON.stringify({
            items: flowItems,
            total: flowItems.length,
            limit: 50,
            offset: 0,
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response('Not found', { status: 404 });
    };
    fetchStub.callsFake(defaultFetch);
  });

  it('starts the fleet page before the user directory', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const paths = fetchStub
      .getCalls()
      .map((call) => new URL(String(call.args[0]), location.origin).pathname);
    const page = paths.indexOf('/api/v1/agents');
    expect(page).to.be.at.least(0);
    expect(paths.indexOf('/api/v1/users')).to.be.greaterThan(page);
  });

  it('paints scoped saved agents while the first page revalidates', async () => {
    invalidateApiCaches();
    localStorage.setItem('preloop.agents.view_mode', 'list');
    agentItems[0].tags = { private_note: 'do not persist this' };
    Object.assign(agentItems[0], {
      cost_withheld: true,
      estimated_cost: 9.99,
      subscription_usage: { api_equivalent_cost: 7.77 },
      subscription_usage_computed: true,
    });
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    let holdAgents = false;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname === '/api/v1/auth/users/me') {
        return new Response(
          JSON.stringify({
            id: 'agent-user',
            account_id: 'agent-account',
            permissions: ['view_agents'],
          })
        );
      }
      if (url.pathname === '/api/v1/agents' && holdAgents) await pending;
      return defaultFetch(input);
    });

    const first = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(first);
    const scope = await getConsoleSnapshotScope(['view_agents']);
    await waitUntil(() => !!readConsoleSnapshot(scope, 'agents-list-v2:all'));
    expect(
      JSON.stringify(readConsoleSnapshot(scope, 'agents-list-v2:all'))
    ).to.not.contain('do not persist this');
    const saved = JSON.stringify(
      readConsoleSnapshot(scope, 'agents-list-v2:all')
    );
    expect(saved).not.to.contain('9.99');
    expect(saved).not.to.contain('7.77');
    first.remove();

    holdAgents = true;
    agentItems = [makeAgent('new', 'Fresh agent', 'claude_code')];
    const second = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    try {
      await waitForAgents(second);
      expect(second.shadowRoot?.textContent).to.contain(
        'Claude Code Workspace'
      );
      expect(second.shadowRoot?.textContent).to.contain('Showing saved agents');
      expect(second.shadowRoot?.textContent).not.to.contain('$9.99');
      expect(second.shadowRoot?.textContent).to.not.contain('Fresh agent');
    } finally {
      release();
    }
    await waitUntil(() =>
      second.shadowRoot?.textContent?.includes('Fresh agent')
    );
    expect(second.shadowRoot?.textContent).to.not.contain(
      'Showing saved agents'
    );
  });

  describe('agent spend compatibility', () => {
    const originalUrl = location.href;
    const priced = {
      estimated_cost: 12.34,
      subscription_usage_computed: true,
      subscription_usage: {
        request_count: 1,
        api_equivalent_cost: 6.78,
        covered_requests: 1,
      },
    };
    let profile: Record<string, unknown> | null;
    let listStatus: number;
    let pendingProfile: Promise<void> | undefined;
    let pendingList: Promise<void> | undefined;

    beforeEach(() => {
      Object.assign(agentItems[0], priced);
      profile = {
        id: 'member',
        account_id: 'example',
        permissions: ['view_agents', 'view_cost'],
      };
      listStatus = 200;
      pendingProfile = undefined;
      pendingList = undefined;
      localStorage.setItem('preloop.agents.view_mode', 'list');
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const path = new URL(String(input), location.origin).pathname;
        if (path === '/api/v1/auth/users/me') {
          const result = profile;
          await pendingProfile;
          return result
            ? Response.json(result)
            : new Response('{}', { status: 503 });
        }
        if (path === '/api/v1/agents') {
          await pendingList;
          if (listStatus !== 200)
            return new Response('{}', { status: listStatus });
        }
        return defaultFetch(input);
      });
    });

    afterEach(() => {
      history.replaceState(history.state, '', originalUrl);
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    });

    async function mount(): Promise<AgentsView> {
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitForAgents(el);
      return el;
    }

    it('rechecks the Classic profile on renewal with no frame choice', async () => {
      const el = await mount();
      expect(el.shadowRoot!.textContent).to.contain('$12.34');
      invalidateApiCaches('refresh');
      await waitUntil(() => !!el['agents']?.items.length);
      expect(el['getListRows']()[0].spend.kind).to.equal('amount');
      profile = null;
      invalidateApiCaches('refresh');
      await waitUntil(() => !!el['agents']?.items.length);
      expect(el['getListRows']()[0].spend.kind).to.equal('withheld');
    });

    it('rechecks expired access on mounted list refresh and restores fresh prices', async () => {
      const clock = sinon.useFakeTimers({ now: Date.now(), toFake: ['Date'] });
      let release!: () => void;
      try {
        const el = await mount();
        expect(el.shadowRoot!.textContent).to.contain('$12.34');
        clock.tick(46000);
        pendingProfile = new Promise<void>((resolve) => (release = resolve));
        const refresh = el['loadAgents']();
        await el.updateComplete;
        expect(el.shadowRoot!.textContent).not.to.contain('$');
        expect(el['getListRows']()[0].requests).to.equal(3);
        release();
        await refresh;
        await el.updateComplete;
        expect(el.shadowRoot!.textContent).to.contain('$12.34');
        expect(
          el['getListRows']()[0].withoutSubscriptions?.value
        ).to.be.closeTo(19.12, 0.001);
      } finally {
        release?.();
        clock.restore();
      }
    });

    it('requires complete metered spend for a list subscription estimate', async () => {
      const el = await mount();
      const row = (): AgentListRow => el['getListRows']()[0];
      expect(row().withoutSubscriptions?.value).to.be.closeTo(19.12, 0.001);
      for (const [amount, coverage, expected] of [
        [null, 0, null],
        [0, null, null],
        [0.25, null, null],
        [0.25, 1, null],
        [0, 0, 6.78],
      ] as const) {
        Object.assign(agentItems[0], {
          estimated_cost: amount,
          cost_unpriced_requests: coverage,
        });
        await el['loadAgents']();
        expect(row().withoutSubscriptions?.value ?? null).to.equal(expected);
      }
      for (const fields of [{ cost_withheld: true }, { estimated_cost: 7 }]) {
        el['handleGatewayActivity']({
          type: 'model_gateway_call',
          payload: { managed_agent_id: 'agent-1', ...fields },
        });
        expect(row().spend.kind).to.equal('withheld');
        expect(row().withoutSubscriptions).to.equal(null);
        expect(el['subscriptionEstimates'].size).to.equal(0);
      }
    });

    for (const result of ['granted', 'withheld', 'failed']) {
      it(`keeps counts without prices on warm return until the ${result} reply`, async () => {
        Object.assign(agentItems[0], {
          total_requests: 2,
          token_usage: {
            total_tokens: 68,
            input_tokens: 42,
            output_tokens: 26,
          },
          cost_unpriced_requests: 1,
        });
        agentItems.push({
          ...makeAgent('free', 'Sample free', 'custom'),
          total_requests: 1,
          estimated_cost: 0,
          cost_unpriced_requests: 0,
          subscription_usage: null,
          subscription_usage_computed: true,
        });
        const first = await mount();
        expect(first.shadowRoot!.textContent).to.contain('≥ $12.34');
        expect(first.shadowRoot!.textContent).to.contain('$0.00');
        first.remove();
        const scope = await getConsoleSnapshotScope();
        const saved = readConsoleSnapshot(scope, 'agents-list-v2:all');
        // A previous bundle could still have saved prices for this member.
        if (result !== 'granted')
          writeConsoleSnapshot(scope, 'agents-list-v2:all', {
            items: agentItems,
          });
        let release!: () => void;
        pendingList = new Promise<void>((resolve) => (release = resolve));
        if (result === 'failed') listStatus = 503;
        if (result === 'withheld')
          agentItems = agentItems.map((row) => ({
            ...row,
            cost_withheld: true,
          }));
        const el = await mount();
        const rows = (): AgentListRow[] => el['getListRows']();
        try {
          expect(el['showingAgentSnapshot']).to.be.true;
          expect(rows()[0].requests).to.equal(2);
          expect(rows()[0].tokenUsage?.total_tokens).to.equal(68);
          expect(rows().map((row) => row.spend)).to.eql([
            { kind: 'unpriced', count: null },
            { kind: 'unpriced', count: null },
          ]);
          expect(rows().every((row) => !row.withoutSubscriptions)).to.be.true;
          expect(el.shadowRoot!.textContent).to.contain('coverage not checked');
          expect(el.shadowRoot!.textContent).not.to.contain('$');
          expect(JSON.stringify(saved)).not.to.match(/12\.34|6\.78/);
        } finally {
          release();
        }
        await waitUntil(() => !el['showingAgentSnapshot'] || !!el['error']);
        await el.updateComplete;
        if (result === 'granted') {
          expect(rows().map((row) => row.spend)).to.eql([
            { kind: 'amount', value: 12.34, unpriced: 1 },
            { kind: 'amount', value: 0, unpriced: 0 },
          ]);
          expect(el.shadowRoot!.textContent).to.contain('$0.00');
        } else {
          expect(el.shadowRoot!.textContent).not.to.contain('$');
          expect(el.shadowRoot!.textContent).to.contain(
            result === 'failed'
              ? 'coverage not checked'
              : 'Cost not shown to you'
          );
          expect(rows()[0].requests).to.equal(2);
        }
      });
    }

    it('prevents an old reader from recovering a vetoed price on 503', async () => {
      const scope = await getConsoleSnapshotScope(['view_agents']);
      const old = { items: agentItems };
      for (const key of [
        'agents-list-v1:all',
        'agents-list-v1:custom',
        'agents-list-v2:custom',
      ])
        writeConsoleSnapshot(scope, key, old);
      writeConsoleSnapshot(scope, 'other-list-v1:all', 'keep');
      agentItems = [{ ...agentItems[0], cost_withheld: true }];
      const el = await mount();
      expect(el.shadowRoot!.textContent).to.contain('Cost not shown to you');
      const savedKey = Object.keys(localStorage).find((key) =>
        key.endsWith('agents-list-v2:all')
      )!;
      const saved = localStorage.getItem(savedKey);
      expect(saved).to.exist;
      el.remove();
      listStatus = 503;
      const fallback = await mount();
      await waitUntil(() => !!fallback['error']);
      expect(fallback.shadowRoot!.textContent).to.contain(
        'Cost not shown to you'
      );
      expect(localStorage.getItem(savedKey)).to.equal(saved);
      const fresh = JSON.stringify(
        readConsoleSnapshot(scope, 'agents-list-v2:all')
      );
      expect(fresh).to.contain('cost_withheld');
      expect(fresh).not.to.contain('12.34');
      expect(fresh).not.to.contain('6.78');
      expect(readConsoleSnapshot(scope, 'agents-list-v1:all')).to.equal(null);
      expect(readConsoleSnapshot(scope, 'agents-list-v1:custom')).to.equal(
        null
      );
      expect(readConsoleSnapshot(scope, 'agents-list-v2:custom')).to.equal(
        null
      );
      expect(readConsoleSnapshot(scope, 'other-list-v1:all')).to.equal('keep');
      expect(localStorage.getItem('preloop.agents.view_mode')).to.equal('list');
    });

    for (const mode of [undefined, false, true]) {
      it(`ignores unmarked money with a restricted profile and choice ${mode}`, async () => {
        if (mode !== undefined) setNewConsoleForTest(mode);
        profile!.permissions = ['view_agents'];
        const scope = await getConsoleSnapshotScope();
        writeConsoleSnapshot(scope, 'agents-list-v2:all', {
          items: agentItems,
        });
        const el = await mount();
        expect(el.shadowRoot!.textContent).to.contain('Cost not shown to you');
        expect(el.shadowRoot!.textContent).not.to.contain('$');
        expect(el['getListRows']()[0].spend.kind).to.equal('withheld');
        expect(el['subscriptionEstimates'].size).to.equal(0);
        for (const rows of [
          el['agents'],
          readConsoleSnapshot(scope, 'agents-list-v2:all'),
        ]) {
          expect(JSON.stringify(rows)).not.to.contain('12.34');
          expect(JSON.stringify(rows)).not.to.contain('6.78');
        }
      });
    }

    it('removes stale cached prices even when the restricted list refresh fails', async () => {
      profile!.permissions = ['view_agents'];
      const scope = await getConsoleSnapshotScope();
      for (const version of ['v1', 'v2'])
        writeConsoleSnapshot(scope, 'agents-list-' + version + ':all', {
          items: agentItems,
        });
      listStatus = 503;
      const el = await mount();
      await waitUntil(() => !!el['error']);
      expect(el.shadowRoot!.textContent).to.contain('Cost not shown to you');
      expect(el.shadowRoot!.textContent).not.to.contain('$');
      for (const version of ['v1', 'v2'])
        expect(
          readConsoleSnapshot(scope, 'agents-list-' + version + ':all')
        ).to.equal(null);
    });

    it('keeps priced pages on ordinary pagination and clears both versions on list denial', async () => {
      const el = await mount();
      const scope = await getConsoleSnapshotScope();
      writeConsoleSnapshot(scope, 'agents-list-v1:all', { items: agentItems });
      agentItems = [makeAgent('second', 'Second', 'custom')];
      await el['loadMoreAgents']();
      expect(el['agents']?.items.map((row) => row.id)).to.deep.equal([
        'agent-1',
        'second',
      ]);
      for (const version of ['v1', 'v2'])
        expect(readConsoleSnapshot(scope, 'agents-list-' + version + ':all')).to
          .exist;
      listStatus = 403;
      await el['loadMoreAgents']();
      expect(el['agents']).to.equal(null);
      for (const version of ['v1', 'v2'])
        expect(
          readConsoleSnapshot(scope, 'agents-list-' + version + ':all')
        ).to.equal(null);
    });

    it('removes other filters on an uncached veto, initial denial or successful update', async () => {
      const el = await mount();
      const scope = await getConsoleSnapshotScope();
      for (const action of ['update', 'search', 'deny']) {
        for (const version of ['v1', 'v2'])
          writeConsoleSnapshot(scope, 'agents-list-' + version + ':custom', {
            items: agentItems,
          });
        if (action === 'update') {
          await el['updateAgent'](el['agents']!.items[0], {
            display_name: 'Updated',
          });
          expect(readConsoleSnapshot(scope, 'agents-list-v2:all')).to.exist;
        } else {
          if (action === 'search') {
            el['searchQuery'] = 'example';
            agentItems[0].cost_withheld = true;
          } else listStatus = 403;
          await el['loadAgents']();
        }
        for (const version of ['v1', 'v2'])
          expect(
            readConsoleSnapshot(scope, 'agents-list-' + version + ':custom')
          ).to.equal(null);
      }
    });

    it('discards a late grant after an account switch without erasing the new rows', async () => {
      let release!: () => void;
      pendingProfile = new Promise<void>((resolve) => (release = resolve));
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).endsWith('/auth/users/me'))
      );
      pendingProfile = undefined;
      profile = {
        id: 'next',
        account_id: 'another',
        permissions: ['view_agents'],
      };
      agentItems = [makeAgent('replacement', 'Replacement', 'custom')];
      localStorage.setItem('accessToken', 'changed');
      invalidateApiCaches();
      try {
        await waitUntil(() => el['agents']?.items[0]?.id === 'replacement');
      } finally {
        release();
      }
      await nextFrame();
      expect(el.shadowRoot!.textContent).not.to.contain('$');
      const scope = await getConsoleSnapshotScope();
      expect(
        JSON.stringify(readConsoleSnapshot(scope, 'agents-list-v2:all'))
      ).to.contain('replacement');
    });

    it('uses the verified profile while the optional frame is still resolving', async () => {
      beginConsoleSession();
      try {
        profile!.permissions = ['view_agents'];
        const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
        expect(el.shadowRoot!.textContent).not.to.contain('$');
        settleConsoleSession();
        await waitForAgents(el);
        expect(el.shadowRoot!.textContent).to.contain('Cost not shown to you');
        expect(el.shadowRoot!.textContent).not.to.contain('$');
      } finally {
        settleConsoleSession();
      }
    });

    async function expectWithheldAfterRefresh(el: AgentsView): Promise<void> {
      invalidateUserProfileCache();
      await el['loadAgents']();
      await el.updateComplete;
      expect(el['getListRows']()[0].spend.kind).to.equal('withheld');
      expect(el.shadowRoot!.textContent).not.to.contain('$');
      expect(JSON.stringify(el['agents'])).not.to.contain('12.34');
      expect(JSON.stringify(el['agents'])).not.to.contain('6.78');
      expect(el['subscriptionEstimates'].size).to.equal(0);
    }

    for (const enabled of [false, true]) {
      it(`respects the active cost grant and a separate row veto with frame ${enabled}`, async () => {
        // The New usage view shares this reader. The default directory has its own data source.
        if (enabled)
          history.replaceState(
            history.state,
            '',
            '/console/agents?view=metrics'
          );
        setNewConsoleForTest(enabled);
        const frame = (permissions: string[]): void =>
          setConsoleSession({
            enabled,
            permissions,
            cache: new ConsoleReadCache({
              account: 'example',
              person: 'member',
              effectivePerson: 'member',
              scope: 'example',
              accessRevision: permissions.join(','),
            }),
          });
        frame(['view_agents', 'view_cost']);
        const el = await mount();
        expect(el.shadowRoot!.textContent).to.contain('$12.34');
        agentItems[0].cost_withheld = true;
        await el['loadAgents']();
        expect(el['getListRows']()[0].spend.kind).to.equal('withheld');
        delete agentItems[0].cost_withheld;
        await el['loadAgents']();
        expect(el['getListRows']()[0].spend).to.deep.include({
          kind: 'amount',
          value: 12.34,
        });
        // A still-granted frame cannot override a narrower profile or lend
        // its rows to another membership.
        const granted = profile!;
        for (profile of [
          { ...granted, permissions: ['view_agents'] },
          { ...granted, permissions: null },
          { ...granted, account_id: 'another' },
          { ...granted, id: 'other' },
        ]) {
          await expectWithheldAfterRefresh(el);
        }
        profile = granted;
        invalidateUserProfileCache();
        await el['loadAgents']();
        await el.updateComplete;
        expect(el.shadowRoot!.textContent).to.contain('$12.34');
        frame(['view_agents']);
        await waitUntil(() => el['agents']?.items[0]?.cost_withheld === true);
        expect(el['subscriptionEstimates'].size).to.equal(0);
        expect(el.shadowRoot!.textContent).not.to.contain('$');
      });
    }

    it('checks a late profile without waiting on the choice service', async () => {
      let release!: () => void;
      pendingProfile = new Promise<void>((resolve) => (release = resolve));
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      try {
        await waitUntil(() =>
          fetchStub
            .getCalls()
            .some((call) => String(call.args[0]).startsWith('/api/v1/agents?'))
        );
        await nextFrame();
        expect(el.shadowRoot!.textContent).not.to.contain('$12.34');
        expect(JSON.stringify(el['agents'])).not.to.contain('12.34');
      } finally {
        release();
      }
      await waitUntil(() => el.shadowRoot!.textContent!.includes('$12.34'));
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/console/me'))
      ).to.be.false;
    });

    it('allows explicit OSS access, then drops prices on failed and incomplete profile reads', async () => {
      profile!.permissions = null;
      const el = await mount();
      expect(el.shadowRoot!.textContent).to.contain('$12.34');
      for (profile of [
        null,
        {},
        { id: 'member' },
        { id: 'member', permissions: null },
        { id: 'member', account_id: 'example' },
        {
          id: 'member',
          account_id: 'example',
          permissions: null,
          enroll_only: true,
        },
      ]) {
        await expectWithheldAfterRefresh(el);
      }
    });
  });

  it('mounts Copilot inventory gaps only with the extension feature', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'list');
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect(el.shadowRoot!.querySelector('copilot-activity-panel')).to.equal(
      null
    );
    el['featureFlags'] = { copilot_seat_activity: true };
    await el.updateComplete;
    const panel = el.shadowRoot!.querySelector('copilot-activity-panel');
    expect(panel).to.not.equal(null);
    expect(panel?.hasAttribute('inventory')).to.equal(true);
  });

  afterEach(() => {
    window.history.replaceState(null, '', originalUrl);
    fetchStub.restore();
    localStorage.clear();
  });

  it('restores multiple pages and shell scroll after an actual browser Back navigation', async () => {
    agentItems = Array.from({ length: 75 }, (_, i) =>
      makeAgent(`agent-${i}`, `Example agent ${i}`, 'claude_code')
    );
    const pageOffsets: number[] = [];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/api/v1/agents/discovery-candidates') {
        return new Response(
          JSON.stringify({ items: [], total: 0, truncated: false })
        );
      }
      if (url.pathname === '/api/v1/agents') {
        const offset = Number(url.searchParams.get('offset') || 0);
        const limit = Number(url.searchParams.get('limit') || 50);
        pageOffsets.push(offset);
        return new Response(
          JSON.stringify({
            items: agentItems.slice(offset, offset + limit),
            total: agentItems.length,
            offset,
            limit,
          })
        );
      }
      return defaultFetch(input);
    });
    const shell = document.createElement('console-shell');
    const shadow = shell.attachShadow({ mode: 'open' });
    shadow.innerHTML =
      '<div class="main-content" style="height:300px;overflow:auto"><slot></slot></div>';
    const scroll = shadow.querySelector('.main-content') as HTMLElement;
    const outlet = document.createElement('div');
    shell.append(outlet);
    document.body.append(shell);
    const router = new Router(outlet);
    try {
      await router.setRoutes(
        [
          { path: '/console/agents', component: 'agents-view' },
          { path: '/console/agents/:agentId', component: 'div' },
        ],
        true
      );
      await router.render(
        '/console/agents?q=Example&seen=last_7_days&kinds=claude_code&table.sort=agent',
        { history: 'push' }
      );
      const el = outlet.querySelector('agents-view') as AgentsView;
      await waitForAgents(el);
      expect((el as any).agents.items).to.have.length(50);
      await (el as any).loadMoreAgents();
      await el.updateComplete;
      expect((el as any).agents.items).to.have.length(75);
      scroll.scrollTop = 250;
      expect(scroll.scrollTop).to.equal(250);
      await router.render('/console/agents/agent-1', { history: 'push' });
      window.history.back();
      await waitUntil(() => !!outlet.querySelector('agents-view'));
      const restored = outlet.querySelector('agents-view') as AgentsView;
      await waitForAgents(restored);
      // History restoration waits for two animation frames, which headless
      // Chromium can throttle in a background page under concurrent testing.
      await waitUntil(
        () => scroll.scrollTop === 250,
        `Scroll restoration: ${JSON.stringify(window.history.state)} / ${scroll.scrollTop}`,
        { timeout: 5000 }
      );
      expect((restored as any).agents.items).to.have.length(75);
      expect(pageOffsets).to.deep.equal([0, 50, 0, 50]);
      expect((restored as any).searchQuery).to.equal('Example');
      expect((restored as any).lastSeenAfter).to.equal('last_7_days');
      expect(restored.agentTable.sorting).to.deep.equal([
        { id: 'agent', desc: false },
      ]);
    } finally {
      router.unsubscribe();
      shell.remove();
    }
  });

  it('does not restore an old scroll position after the user changes filters', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const port = { scrollTop: 0 };
    const stub = sinon.stub(el as any, 'scrollPort').returns(port);
    try {
      (el as any).restoreListPosition = { top: 250, count: 0 };
      const restoring = (el as any).restorePosition();
      (el as any).searchQuery = 'new search';
      (el as any).syncListFilters();
      await restoring;
      expect(port.scrollTop).to.equal(0);
    } finally {
      stub.restore();
    }
  });

  it('round trips investigation filters, sorting and position through the URL and Back state', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    (el as any).handleSearchChange(
      new CustomEvent('search-change', { detail: { value: 'demo agent' } })
    );
    (el as any).handleLastSeenAfterChange({ target: { value: 'last_7_days' } });
    (el as any).handleAgentKindChange('all', false);
    (el as any).handleAgentKindChange('claude_code', true);
    el.agentTable.setSorting([{ id: 'agent', desc: false }]);
    (el as any).onBeforeLeave();
    expect(new URLSearchParams(location.search).get('q')).to.equal(
      'demo agent'
    );
    expect(new URLSearchParams(location.search).get('seen')).to.equal(
      'last_7_days'
    );
    expect(window.history.state.agentsPosition).to.have.property('top');
    el.remove();
    const restored = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitForAgents(restored);
    expect((restored as any).searchQuery).to.equal('demo agent');
    expect((restored as any).lastSeenAfter).to.equal('last_7_days');
    expect((restored as any).agentKinds).to.deep.equal(['claude_code']);
    expect(restored.agentTable.sorting).to.deep.equal([
      { id: 'agent', desc: false },
    ]);
  });

  it('links only known model IDs in cards and keeps alias-only models readable', async () => {
    agentItems = [
      {
        ...makeAgent('known', 'Known model', 'claude_code'),
        configured_model_id: 'model-1',
        configured_model_alias: 'provider/long-model-alias',
      },
      {
        ...makeAgent('alias', 'Alias only', 'claude_code'),
        configured_model_alias: 'provider/alias-only',
      },
      {
        ...makeAgent('missing', 'No metadata', 'claude_code'),
        latest_model_alias: null,
      },
    ];
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const links = Array.from(
      el.shadowRoot!.querySelectorAll<HTMLAnchorElement>(
        'a[href*="/ai-models/"]'
      )
    );
    expect(links.map((link) => link.getAttribute('href'))).to.deep.equal([
      '/console/ai-models/model-1',
    ]);
    expect(el.shadowRoot?.textContent).to.contain('provider/alias-only');
    const cards = el.shadowRoot!.querySelectorAll('.agent-card');
    expect(cards[1].querySelector('details')?.open).to.equal(false);
    expect(cards[1].textContent).to.contain('Last seen');
  });

  it('cancels the pending search when leaving the Agents view', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      el['handleSearchChange'](
        new CustomEvent('search-change', { detail: { value: 'example' } })
      );
      el.remove();
      fetchStub.resetHistory();
      clock.tick(400);
      expect(fetchStub.callCount).to.equal(0);
    } finally {
      clock.restore();
    }
  });

  it('does not mount or fetch deployment-only catalogs until the dialog opens', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect(el.shadowRoot!.querySelector('preloop-agent-deployer')).to.equal(
      null
    );
    expect(
      fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).includes('/agent-deployments/capabilities')
        )
    ).to.have.length(0);
    expect(
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]) === '/api/v1/ai-models')
    ).to.have.length(1);
    (el as any).showDeployDialog = true;
    await el.updateComplete;
    const wizard = el.shadowRoot!.querySelector('preloop-deploy-wizard')!;
    await wizard.updateComplete;
    const persistent = Array.from(
      wizard.shadowRoot!.querySelectorAll('button')
    ).find((button) => button.textContent?.includes('Deploy Persistent Agent'));
    expect(wizard.shadowRoot!.textContent).to.include('Connect a custom agent');
    persistent!.click();
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[0]).includes('/agent-deployments/capabilities')
        )
    );
  });

  it('renders agents while flows and editor catalogs are still pending', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (
        input.toString().startsWith('/api/v1/flows') ||
        input.toString() === '/api/v1/ai-models'
      )
        await pending;
      return defaultFetch(input);
    });
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    try {
      await waitForAgents(el);
      expect(el.shadowRoot!.textContent).to.include('Claude Code Workspace');
    } finally {
      release();
    }
  });

  it('does not render fleet coverage or request fleet endpoints', async () => {
    // Device fleet visibility is an admin surface outside the Agents page.
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect(el.shadowRoot!.querySelector('fleet-coverage-panel')).to.equal(null);
    expect(customElements.get('fleet-coverage-panel')).to.equal(undefined);
    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    expect(urls.filter((url) => url.includes('/api/v1/fleet/'))).to.deep.equal(
      []
    );
  });

  it('treats an agents page without items as empty instead of crashing', async () => {
    // A partial response (an older server, a generic stub) used to throw
    // "reading 'length'" from the count label on every render.
    const errors: unknown[] = [];
    const onError = (event: PromiseRejectionEvent | ErrorEvent) =>
      errors.push('reason' in event ? event.reason : event.error);
    window.addEventListener('unhandledrejection', onError);
    window.addEventListener('error', onError);
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = input.toString();
      // The discovery panel has its own data shape; keep it out of this test.
      if (url.startsWith('/api/v1/agents/discovery-')) {
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      // Only the list itself: the other /agents endpoints keep their data.
      if (/^\/api\/v1\/agents(?:\?|$)/.test(url)) {
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return defaultFetch(input);
    });
    try {
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitUntil(() => !(el as any).loading, 'Agents did not load');
      await el.updateComplete;
      await nextFrame();
      expect((el as any).agents.items).to.deep.equal([]);
      expect((el as any).resultsLabel).to.equal('0 agents');
      expect(errors).to.deep.equal([]);
    } finally {
      window.removeEventListener('unhandledrejection', onError);
      window.removeEventListener('error', onError);
    }
  });

  it('does not request flows when flow kinds are filtered out', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    fetchStub.resetHistory();
    (el as any).agentKinds = ['claude_code'];
    await (el as any).loadAgents();
    expect(
      fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString().startsWith('/api/v1/flows'))
    ).to.have.length(0);
  });

  it('keeps the Agent column readable at the table minimum width', async () => {
    await loadShoelaceTokens();
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    // The test page is narrower than the table, so the table sits at its
    // min-width: the one width where a fixed-layout auto column is starved
    // first. Agent is that column. It used to compute to 0px here, which is
    // how the name column vanished at zoomed and laptop widths in prod.
    const table = el.shadowRoot!.querySelector('table.agents-table')!;
    const agentHeader = table.querySelectorAll('thead th')[1];
    expect(agentHeader.textContent).to.contain('Agent');
    // 32px of padding plus the 180px .agent-identity block.
    expect(
      agentHeader.getBoundingClientRect().width,
      'Agent column width at min-width'
    ).to.be.at.least(212);

    const cell = table
      .querySelector('tbody .agent-cell')!
      .getBoundingClientRect();
    const text = table
      .querySelector('tbody .agent-cell .agent-identity-text')!
      .getBoundingClientRect();
    expect(text.width, 'room for a name beside the icon').to.be.at.least(100);
    expect(text.left, 'name starts inside its cell').to.be.at.least(cell.left);
    expect(text.right, 'name ends inside its cell').to.be.at.most(
      cell.right + 1
    );
  });

  it('fits a large token figure inside the tokens column', async () => {
    await loadShoelaceTokens();
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        token_usage: {
          input_tokens: 780000000,
          output_tokens: 207654321,
          total_tokens: 987654321,
          cache_read_tokens: 500000000,
          uncached_input_tokens: 280000000,
          cache_hit_ratio: 0.64,
        },
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cell = el.shadowRoot!.querySelector('tbody td.numeric + td.numeric')!;
    const figures = cell.querySelector('token-figures')!;
    await (figures as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    expect((figures.shadowRoot?.textContent || '').trim()).to.equal('987.7M');
    // The breakdown used to overrun this column and lose the end of the
    // cache segment to the cell's own ellipsis. One total fits.
    expect(
      figures.getBoundingClientRect().right,
      'token figure ends inside its cell'
    ).to.be.at.most(cell.getBoundingClientRect().right + 1);
  });

  it('puts the select-all box on the same x as the row boxes', async () => {
    await loadShoelaceTokens();
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const table = el.shadowRoot!.querySelector('table.agents-table')!;
    const head = table.querySelector(
      'thead th.select-cell list-select-checkbox'
    )!;
    const row = table.querySelector(
      'tbody td.select-cell list-select-checkbox'
    )!;
    expect(Math.round(head.getBoundingClientRect().left)).to.equal(
      Math.round(row.getBoundingClientRect().left)
    );

    // The cell must never paint the view's ellipsis beside the box.
    const td = table.querySelector('tbody td.select-cell')!;
    expect(getComputedStyle(td).overflow).to.equal('visible');
    expect(getComputedStyle(td).textOverflow).to.equal('clip');
  });

  it('puts the card checkbox beside the icon, not over it', async () => {
    await loadShoelaceTokens();
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const card = el.shadowRoot!.querySelector('sl-card.agent-card')!;
    const select = card.querySelector('.title-row .card-select')!;
    expect(select, 'checkbox lives in the title row').to.exist;
    expect(getComputedStyle(select).position).to.equal('static');
    const icon = select.nextElementSibling!;
    expect(icon, 'icon follows the checkbox').to.exist;
    const s = select.getBoundingClientRect();
    const i = icon.getBoundingClientRect();
    expect(s.width, 'checkbox renders at a size').to.be.greaterThan(0);
    expect(s.right, 'checkbox ends before the icon starts').to.be.at.most(
      i.left + 0.5
    );
  });

  it('keeps the toolbar and table in place while the first agent list arrives', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (input.toString().startsWith('/api/v1/agents')) await pending;
      return defaultFetch(input);
    });
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    const root = el.shadowRoot!;
    const toolbar = root.querySelector('list-toolbar')!;
    const table = root.querySelector('table.agents-table');
    try {
      expect(
        root.querySelector('view-header')!.getAttribute('description')
      ).to.equal('');
      expect(table!.querySelectorAll('tr.skeleton-row')).to.have.length(8);
    } finally {
      release();
    }
    await waitForAgents(el);
    expect(root.querySelector('list-toolbar')).to.equal(toolbar);
    expect(root.querySelector('table.agents-table')).to.equal(table);
    expect(table!.querySelector('.skeleton-row')).to.equal(null);
  });

  it('renders enrolled agents in the list and links to agent detail', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);

    await waitForAgents(el);

    const text = el.shadowRoot?.textContent || '';
    expect(text).to.contain('Claude Code Workspace');

    // The section description renders inside the shared view-header.
    const header = el.shadowRoot?.querySelector('view-header');
    expect(
      el.shadowRoot?.querySelector('view-header')?.getAttribute('description')
    ).to.equal('');

    // Nothing persisted means the table, not the canvas.
    const table = el.shadowRoot?.querySelector('table.agents-table');
    expect(table, 'list view is the default').to.exist;

    const nameLink = table?.querySelector<HTMLAnchorElement>(
      'tbody .agent-cell a.row-link'
    );
    expect(nameLink?.textContent?.trim()).to.equal('Claude Code Workspace');
    expect(nameLink?.getAttribute('href')).to.equal('/console/agents/agent-1');
    expect(
      table?.querySelector('tbody .row-subtitle')?.textContent?.trim()
    ).to.equal('Claude Code');
  });

  it('renders the three view options and remembers the chosen one', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const toolbar = el.shadowRoot?.querySelector('list-toolbar');
    const buttons = Array.from(
      toolbar?.shadowRoot?.querySelectorAll(
        'sl-button-group sl-button[data-view]'
      ) || []
    );
    expect(buttons.map((b) => b.getAttribute('data-view'))).to.deep.equal([
      'list',
      'cards',
      'canvas',
    ]);
    expect(buttons.map((b) => b.textContent?.trim())).to.deep.equal([
      'List',
      'Cards',
      'Canvas',
    ]);
    expect(buttons[0].getAttribute('variant')).to.equal('primary');
    expect(buttons[0].getAttribute('aria-pressed')).to.equal('true');

    (buttons[2] as HTMLElement).click();
    await el.updateComplete;

    expect(localStorage.getItem('preloop.agents.view_mode')).to.equal('canvas');
    expect(el.shadowRoot?.querySelector('table.agents-table')).to.not.exist;
  });

  it('honours a persisted cards preference over the list default', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    expect(el.shadowRoot?.querySelector('table.agents-table')).to.not.exist;
    const cardLink = el.shadowRoot?.querySelector<HTMLAnchorElement>(
      '.cards a.agent-name'
    );
    expect(cardLink?.getAttribute('href')).to.equal('/console/agents/agent-1');
  });

  // #2821: a card names the agent and its kind; the source id is internal.
  for (const mode of ['canvas', 'cards']) {
    it(`does not print the raw source id on ${mode} cards`, async () => {
      agentItems = [
        {
          ...makeAgent('agent-1', 'Release helper', 'claude_code'),
          session_source_id: 'custom_0a1b2c3d4e5f',
        },
      ];
      localStorage.setItem('preloop.agents.view_mode', mode);
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitForAgents(el);
      await waitUntil(
        () => (el.shadowRoot?.textContent || '').includes('Release helper'),
        'agent card rendered'
      );
      const root = el.shadowRoot!;
      const visible = Array.from(
        root.querySelectorAll<HTMLElement>('*:not(details *)')
      )
        .filter((node) => node.children.length === 0)
        .map(
          (node) => `${node.textContent} ${node.getAttribute('title') ?? ''}`
        )
        .join(' ');
      expect(visible).to.not.contain('custom_0a1b2c3d4e5f');
      expect(root.textContent).to.contain('Claude Code');
    });
  }

  it('pays the page box with .console-page only on the full-bleed canvas', async () => {
    // List and cards are ordinary shell pages: the shell centres the column
    // and pays the side inset, so paying it here too moved the header 2rem
    // in from the Flows header and made the list 64px narrower.
    const list = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(list);
    expect(
      list.shadowRoot?.querySelector('.content-bounds.console-page'),
      'header band on the list'
    ).to.not.exist;
    expect(
      list.shadowRoot?.querySelector('.list-bounds.console-page'),
      'list card'
    ).to.not.exist;

    // The canvas asks the shell for the whole window, so there it draws the
    // box itself.
    localStorage.setItem('preloop.agents.view_mode', 'canvas');
    const canvas = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await canvas.updateComplete;
    expect(
      canvas.shadowRoot?.querySelector('.content-bounds.console-page'),
      'header band on the canvas'
    ).to.exist;
  });

  it('gives every column a sortable header with aria-sort', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const headers = Array.from(
      el.shadowRoot?.querySelectorAll('table.agents-table thead th') || []
    );
    // The first header is the select-all checkbox, which carries no text.
    // Owner and Model start hidden so the default columns fit 1440px.
    expect(headers.map((th) => th.textContent?.trim())).to.deep.equal([
      '',
      'Agent',
      'Status',
      'Requests / executions',
      // Tokens come before cost: volume is the fact, price is the
      // consequence of it.
      'Tokens',
      'Est. spend',
      'Without subscriptions',
      'Last seen',
      'Actions',
    ]);

    // Index 0 is the select-all checkbox.
    // The totals are all time, whatever the Last seen filter says, so the
    // headers say so (U-16).
    const spendButton = headers[5].querySelector('.sort-button');
    expect(spendButton?.getAttribute('aria-label')).to.equal(
      'Estimated spend, all time'
    );
    expect(spendButton?.getAttribute('title')).to.equal(
      'Estimated spend, all time'
    );
    // The cell states one total, so the header names that rather than the
    // split it no longer shows.
    const tokensButton = headers[4].querySelector('.sort-button');
    expect(tokensButton?.getAttribute('aria-label')).to.equal(
      'Total tokens, input plus output, all time'
    );
    const requestsButton = headers[3].querySelector('.sort-button');
    for (const attribute of ['title', 'aria-label']) {
      expect(requestsButton?.getAttribute(attribute)).to.equal(
        'Agent requests and flow executions, all time'
      );
    }

    const lastSeen = headers[7];
    expect(lastSeen.getAttribute('aria-sort'), 'default sort').to.equal(
      'descending'
    );
    expect(headers[1].getAttribute('aria-sort')).to.equal('none');

    const dataTable = () =>
      el.shadowRoot!.querySelector('data-table') as HTMLElement & {
        updateComplete: Promise<unknown>;
      };
    const settle = async () => {
      await el.updateComplete;
      await dataTable().updateComplete;
    };
    lastSeen.querySelector<HTMLButtonElement>('.sort-button')?.click();
    await settle();
    expect(
      el.shadowRoot
        ?.querySelectorAll('table.agents-table thead th')[7]
        .getAttribute('aria-sort')
    ).to.equal('ascending');

    headers[1].querySelector<HTMLButtonElement>('.sort-button')?.click();
    await settle();
    const after = el.shadowRoot?.querySelectorAll(
      'table.agents-table thead th'
    );
    expect(after?.[1].getAttribute('aria-sort')).to.equal('ascending');
    expect(after?.[7].getAttribute('aria-sort')).to.equal('none');

    // The picker offers the two hidden columns back.
    const picker = el.agentTable.pickerColumns;
    expect(
      picker.filter((column) => !column.visible).map((column) => column.id)
    ).to.deep.equal(['owner', 'model']);
    el.agentTable.setVisible('owner', true);
    await settle();
    expect(
      Array.from(
        el.shadowRoot!.querySelectorAll('table.agents-table thead th')
      ).map((th) => th.textContent?.trim())
    ).to.include('Owner');
    el.agentTable.resetColumns();
  });

  it('links the owner column to the person page', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Owned agent', 'claude_code'),
        owner_user_id: 'user-7',
        owner_username: 'jane',
      },
      makeAgent('agent-2', 'Unowned agent', 'claude_code'),
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    el.agentTable.setVisible('owner', true);
    await el.updateComplete;

    const owner = el.shadowRoot!.querySelector(
      'table.agents-table tbody a[href="/console/settings/users/user-7"]'
    );
    expect(owner?.textContent?.trim()).to.equal('jane');
    expect(el.shadowRoot!.textContent).to.contain('Unassigned');
    el.agentTable.resetColumns();
  });

  it('shows the status chip taxonomy and a right-aligned request count', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        total_requests: 1234,
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const chip = el.shadowRoot?.querySelector('tbody sl-badge.status-chip');
    // The server's turn state, never recency ("Active now" lives in Last seen).
    expect(chip?.textContent?.trim()).to.equal('Your turn');
    expect(chip?.getAttribute('variant')).to.equal('neutral');
    // Wave 4: a state is a tint. The class carries the soft recipe; only a
    // header count or a failed run opts back into a solid pill.
    expect(chip?.classList.contains('solid'), 'row state is a solid pill').to.be
      .false;

    const numeric = el.shadowRoot?.querySelectorAll('tbody td.numeric');
    expect(numeric?.[0].textContent).to.contain('1.2K');
    expect(numeric?.[0].textContent).to.contain('1,234 requests');
  });

  it('keeps spend and the row controls in view beside mixed counts', async () => {
    await loadShoelaceTokens();
    localStorage.setItem('preloopAgentKindsHidden', '[]');
    Object.assign(agentItems[0], {
      estimated_cost: 12345678.91,
      cost_unpriced_requests: 0,
      subscription_usage_computed: true,
      subscription_usage: {
        request_count: 2,
        covered_requests: 1,
        api_equivalent_cost: 0.11,
      },
    });
    flowItems = [
      {
        id: 'priced',
        name: 'Scheduled check',
        execution_stats: { total_execs: 7, estimated_cost: 12345.67 },
      },
      {
        id: 'unpriced',
        name: 'Review',
        execution_stats: { total_execs: 1, unpriced_requests: 1 },
      },
    ];
    // The shell supplies the compact body face and the available width
    // after subtracting the navigation rail and page insets.
    const el = await fixture<AgentsView>(html`
      <agents-view
        style="width: 724px; font: 14px system-ui; font-variant-numeric: tabular-nums"
      ></agents-view>
    `);
    await waitForAgents(el);
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-selection-id="priced"]')
    );
    const scroll = el.shadowRoot!.querySelector<HTMLElement>('.table-scroll')!;
    const within = (selector: string): HTMLElement => {
      const item = scroll.querySelector<HTMLElement>(selector)!;
      const bounds = item.getBoundingClientRect();
      expect(bounds.width, selector).to.be.greaterThan(0);
      expect(bounds.right, selector).to.be.at.most(
        scroll.getBoundingClientRect().right + 1
      );
      expect(item.scrollWidth, selector).to.be.at.most(item.clientWidth + 1);
      return item;
    };
    for (const width of [724, 788, 1125, 1144]) {
      el.style.width = `${width}px`;
      await nextFrame();
      within('th.col-spend');
      const sort = within('th.col-requests .sort-button');
      sort.focus();
      expect(el.shadowRoot!.activeElement).to.equal(sort);
      expect(parseFloat(getComputedStyle(sort).outlineOffset)).to.be.below(0);
      within('th.col-without_subscriptions .sort-button');
      within('th.col-last_seen');
      within('th.actions-cell');
      within('td.actions-cell');
      const spend = within('[data-selection-id="priced"] .spend-cell');
      expect(spend.innerText).to.contain('$12,345.67');
      expect(
        within('[data-selection-id="agent-1"] .spend-cell').innerText
      ).to.contain('$12,345,678.91');
      const cell = within('[data-selection-id="agent-1"] .subscription-cell');
      const estimate = cell.querySelector('[aria-hidden="true"]')!;
      expect(estimate.textContent).to.equal('≥ $12,345,679.02');
      expect(
        estimate.getBoundingClientRect().height,
        'one complete figure'
      ).to.be.lessThan(1.6 * parseFloat(getComputedStyle(estimate).fontSize));
      expect(cell.textContent).to.contain('at least $12,345,679.02');
      expect(
        within('[data-selection-id="unpriced"] .spend-cell').innerText
      ).to.contain('Unpriced');
      expect(
        within('[data-selection-id="priced"] td.numeric').innerText
      ).to.match(/7\s+executions/);
      expect(
        within('[data-selection-id="unpriced"] td.numeric').innerText
      ).to.match(/1\s+execution\b/);
      expect(
        within('[data-selection-id="agent-1"] td.numeric').innerText
      ).to.match(/3\s+requests/);
    }
    el.agentTable.setVisible('owner', true);
    el.agentTable.setVisible('model', true);
    await waitUntil(
      () =>
        scroll.querySelector('th.col-model')?.clientWidth ===
        el.agentTable.widthOfColumn('model')
    );
    expect(scroll.scrollWidth).to.be.greaterThan(scroll.clientWidth);
    expect(
      within('td.agent-cell').getBoundingClientRect().width
    ).to.be.at.least(212);
    el.agentTable.resetColumns();
  });

  it('states the token total before cost, with the split in the tooltip', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        token_usage: {
          prompt_tokens: 12400,
          completion_tokens: 3100,
          total_tokens: 15500,
          input_tokens: 12400,
          output_tokens: 3100,
          cache_read_tokens: 8200,
          cache_write_tokens: 300,
          uncached_input_tokens: 3900,
          cache_hit_ratio: 0.6777,
        },
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cells = Array.from(
      el.shadowRoot?.querySelectorAll('tbody tr td') || []
    );
    const tokenIndex = cells.findIndex((cell) =>
      cell.querySelector('token-figures')
    );
    const costIndex = cells.findIndex((cell) =>
      (cell.textContent || '').includes('$0.42')
    );
    expect(tokenIndex, 'tokens are stated before cost').to.be.lessThan(
      costIndex
    );

    const figures = cells[tokenIndex].querySelector('token-figures')!;
    await (figures as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    // The default list states one number. The in/out/cache breakdown needed
    // more width than the column has and was clipped mid-word, so it lives
    // in the tooltip and on the agent's own page.
    const text = (figures.shadowRoot?.textContent || '')
      .replace(/\s+/g, ' ')
      .trim();
    expect(text).to.equal('15.5K');
    expect(text).to.not.contain('in');
    expect(text).to.not.contain('cache');
    const exact = figures.shadowRoot?.querySelector('.figures');
    expect(exact?.getAttribute('title')).to.contain('12,400 input tokens');
    expect(exact?.getAttribute('title')).to.contain('15,500 total');
  });

  it('states lifetime tokens on a flow row, beside its lifetime spend', async () => {
    // The agents list asks for flows with no window, so the row shows the
    // all-time spend. Without the all-time token projection behind it the
    // cell was permanently empty next to a real dollar figure.
    agentItems = [];
    // Flows are off by default in the kind filter; nothing hidden means the
    // list shows them, which is when the row has a spend cell at all.
    localStorage.setItem('preloopAgentKindsHidden', '[]');
    flowItems = [
      {
        id: 'flow-1',
        name: 'Nightly Triage',
        flow_status: 'active',
        owner_username: 'ada',
        ai_model_id: null,
        execution_stats: {
          total_execs: 4,
          running_execs: 0,
          last_seen_at: '2026-03-10T10:00:00Z',
          estimated_cost: 1.25,
          token_usage: {
            prompt_tokens: 9000,
            completion_tokens: 1200,
            total_tokens: 10200,
            input_tokens: 9000,
            output_tokens: 1200,
            cache_read_tokens: 6000,
            cache_write_tokens: 0,
            uncached_input_tokens: 3000,
            cache_hit_ratio: 0.6667,
          },
        },
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const row = el.shadowRoot?.querySelector('tbody tr');
    expect(row?.textContent).to.contain('Nightly Triage');
    const figures = row?.querySelector('token-figures')!;
    await (figures as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const text = (figures.shadowRoot?.textContent || '')
      .replace(/\s+/g, ' ')
      .trim();
    expect(text).to.equal('10.2K');
    expect(
      figures.shadowRoot?.querySelector('.figures')?.getAttribute('title')
    ).to.contain('9,000 input tokens');
  });

  it('shows a dash, not $0.00, for withheld spend and sorts it last', async () => {
    agentItems = [
      {
        ...makeAgent('withheld', 'Withheld spend', 'claude_code'),
        estimated_cost: null,
        cost_withheld: true,
      },
      {
        ...makeAgent('zero', 'Real zero', 'claude_code'),
        estimated_cost: 0,
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const row = (name: string) =>
      Array.from(el.shadowRoot!.querySelectorAll('tbody tr')).find((tr) =>
        tr.textContent?.includes(name)
      )!;
    expect(row('Withheld spend').textContent).not.to.contain('$');
    expect(
      row('Withheld spend')
        .querySelector('[data-testid="spend-absent"]')!
        .getAttribute('title')
    ).to.equal('Cost not shown to you');
    expect(row('Real zero').textContent).to.contain('$0.00');
    el.agentTable.setSorting([{ id: 'spend', desc: true }]);
    await el.updateComplete;
    const names = Array.from(el.shadowRoot!.querySelectorAll('tbody tr')).map(
      (tr) => (tr.textContent || '').includes('Withheld')
    );
    expect(names).to.deep.equal([false, true]);
  });

  it('keeps absent and null spend distinct from priced zero on a mixed page', async () => {
    profilePermissions = ['view_agents', 'view_cost'];
    agentItems = [
      {
        id: 'shared',
        resource_type: 'managed_agent',
        name: 'Shared',
        display_name: 'Shared',
        owner_name: 'Parent account',
        agent_kind: 'runtime',
        is_shared: true,
        read_only: true,
      },
      {
        ...makeAgent('missing', 'Missing amount', 'runtime'),
        estimated_cost: undefined,
        cost_unpriced_requests: 1,
      },
      {
        ...makeAgent('null', 'Null amount', 'runtime'),
        estimated_cost: null,
        cost_unpriced_requests: 1,
      },
      {
        ...makeAgent('zero', 'Priced zero', 'runtime'),
        estimated_cost: 0,
        cost_unpriced_requests: 0,
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const rows = Array.from(el.shadowRoot!.querySelectorAll('tbody tr'));
    const text = (name: string) =>
      rows.find((row) => row.textContent?.includes(name))!.textContent;
    expect(text('Shared')).to.contain('Cost not shown to you');
    expect(text('Shared')).not.to.contain('$');
    for (const name of ['Missing amount', 'Null amount']) {
      expect(text(name)).to.contain('Unpriced');
      expect(text(name)).not.to.contain('$');
    }
    expect(text('Priced zero')).to.contain('$0.00');
  });

  it('hides supplied spend from a profile without view_cost, list and narrow cards', async () => {
    profilePermissions = ['view_agents'];
    agentItems = [
      {
        ...makeAgent('paid', 'Paid agent', 'claude_code'),
        estimated_cost: 0.42,
      },
      { ...makeAgent('zero', 'Zero agent', 'claude_code'), estimated_cost: 0 },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const shown = (): string =>
      [
        el.shadowRoot!.textContent,
        ...Array.from(el.shadowRoot!.querySelectorAll('*')).flatMap((node) =>
          Array.from(node.attributes).map((attr) => attr.value)
        ),
      ].join(' ');
    await waitUntil(() => shown().includes('Cost not shown to you'));
    expect(shown()).not.to.match(/0\.42|\$/);
    (el as unknown as { narrowViewport: boolean }).narrowViewport = true;
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('.cards')).to.exist;
    expect(shown()).not.to.match(/0\.42|\$/);
    expect(el.shadowRoot!.querySelector('[data-testid="card-spend"]')).to.equal(
      null
    );
  });

  it('shows a relative last seen with the absolute time on hover', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cell = el.shadowRoot?.querySelector('tbody td.last-seen-cell');
    expect(cell?.textContent?.trim()).to.not.contain('2026-03-10T10:00:00Z');
    expect(cell?.getAttribute('title'))
      .to.be.a('string')
      .and.to.have.length.greaterThan(0);
  });

  it('falls back to cards on a narrow viewport without losing the preference', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect(el.shadowRoot?.querySelector('table.agents-table')).to.exist;

    // Simulate the matchMedia listener firing for a phone-width viewport.
    (el as unknown as { narrowViewport: boolean }).narrowViewport = true;
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('table.agents-table')).to.not.exist;
    expect(el.shadowRoot?.querySelector('.cards')).to.exist;
    // The switcher still reports List as the chosen view.
    expect(
      el.shadowRoot
        ?.querySelector('list-toolbar')
        ?.shadowRoot?.querySelector('sl-button[data-view="list"]')
        ?.getAttribute('aria-pressed')
    ).to.equal('true');
  });

  it('paints cards on a narrow viewport even when canvas is stored', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'canvas');

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect(el.shadowRoot?.querySelector('.agent-node')).to.exist;

    (el as unknown as { narrowViewport: boolean }).narrowViewport = true;
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('.agent-node')).to.not.exist;
    expect(el.shadowRoot?.querySelector('.cards')).to.exist;
    expect(localStorage.getItem('preloop.agents.view_mode')).to.equal('canvas');
    expect(
      el.shadowRoot
        ?.querySelector('list-toolbar')
        ?.shadowRoot?.querySelector('sl-button[data-view="canvas"]')
        ?.getAttribute('aria-pressed')
    ).to.equal('true');
  });

  it('debounces toolbar search and fetches with the query', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const agentUrls = () =>
      fetchStub
        .getCalls()
        .map((call) =>
          typeof call.args[0] === 'string'
            ? call.args[0]
            : call.args[0].toString()
        )
        .filter(
          (url: string) =>
            url.startsWith('/api/v1/agents') &&
            // The "Not yet governed" panel has its own call.
            !url.startsWith('/api/v1/agents/discovery-')
        );

    const before = agentUrls();
    expect(before.some((url: string) => url.includes('query='))).to.be.false;

    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      el.shadowRoot?.querySelector('list-toolbar')?.dispatchEvent(
        new CustomEvent('search-change', {
          detail: { value: 'claude' },
          bubbles: true,
          composed: true,
        })
      );

      clock.tick(399);
      expect(agentUrls()).to.deep.equal(before);

      clock.tick(1);
    } finally {
      clock.restore();
    }

    await waitUntil(
      () => agentUrls().some((url: string) => url.includes('query=claude')),
      'search fetch did not include the query'
    );
  });

  it('searches an owner by the name the list shows', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const owners = () =>
      fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin))
        .filter((url) => url.pathname === '/api/v1/agents')
        .map((url) => url.searchParams.get('owner'));
    for (const [search, owner] of [
      ['owner:"Jane Doe"', 'Jane Doe'],
      ['owner:jane@example.com', 'jane@example.com'],
      ['owner:jane.doe', 'jane.doe'],
    ]) {
      el.shadowRoot!.querySelector('list-toolbar')!.dispatchEvent(
        new CustomEvent('search-change', {
          detail: { value: search },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => owners().includes(owner),
        `no request for ${owner}`,
        { timeout: 3000 }
      );
    }
  });

  it('renders claude_desktop agents and agents of unknown kinds', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'canvas');
    agentItems = [
      makeAgent('agent-desktop', 'My Claude Desktop', 'claude_desktop'),
      makeAgent('agent-unknown', 'Mystery Agent', 'some_future_kind'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);

    await waitForAgents(el);

    const text = el.shadowRoot?.textContent || '';
    expect(text).to.contain('My Claude Desktop');
    expect(text).to.contain('Mystery Agent');

    const agentNodes = el.shadowRoot?.querySelectorAll('.agent-node');
    expect(agentNodes?.length).to.equal(2);
  });

  it('omits the agent kind allowlist by default so unknown kinds are fetched', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);

    await waitForAgents(el);

    const agentUrls = fetchStub
      .getCalls()
      .map((call) =>
        typeof call.args[0] === 'string'
          ? call.args[0]
          : call.args[0].toString()
      )
      .filter(
        (url: string) =>
          url.startsWith('/api/v1/agents') &&
          // The "Not yet governed" panel has its own call.
          !url.startsWith('/api/v1/agents/discovery-')
      );
    expect(agentUrls.length).to.be.greaterThan(0);
    for (const url of agentUrls) {
      expect(url).to.not.contain('agent_kind');
    }
  });

  it('skips the agents API call and renders empty when all kinds are hidden', async () => {
    // Hiding every kind means nothing can match — the view must not fall back
    // to a sentinel agent_kind value; it should not call the agents API at all.
    localStorage.setItem(
      'preloopAgentKindsHidden',
      JSON.stringify([
        'openclaw',
        'opencode',
        'claude_code',
        'claude_desktop',
        'codex',
        'gemini_cli',
        'hermes',
        'pi',
        'deepseek',
        'cursor',
        'devin',
        'desktop_agent',
        'custom',
        'api',
        'windsurf',
        'vscode',
        'copilot_cli',
        'antigravity',
        'flows',
      ])
    );
    localStorage.setItem('preloop.agents.view_mode', 'cards');

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);

    // Cards mode has no spinner; the empty-state renders once loading is done.
    await waitUntil(() => !!el.shadowRoot?.querySelector('.empty-state'));

    const agentUrls = fetchStub
      .getCalls()
      .map((call) =>
        typeof call.args[0] === 'string'
          ? call.args[0]
          : call.args[0].toString()
      )
      .filter(
        (url: string) =>
          url.startsWith('/api/v1/agents') &&
          // The "Not yet governed" panel has its own call.
          !url.startsWith('/api/v1/agents/discovery-')
      );
    expect(agentUrls).to.have.length(0);

    const agentNodes = el.shadowRoot?.querySelectorAll('.agent-node');
    expect(agentNodes?.length ?? 0).to.equal(0);
    const emptyState = el.shadowRoot?.querySelector('.empty-state');
    expect(emptyState).to.exist;
    expect(emptyState?.textContent).to.contain('No agents match these filters');
    // The account may well have agents: a filter is not a first visit.
    expect((el as any).showOnboardingDialog).to.equal(false);
  });

  it('offers Reset filters from the filtered empty state', async () => {
    localStorage.setItem(
      'preloopAgentKindsHidden',
      JSON.stringify(['claude_code', 'flows'])
    );
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitUntil(() => !!el.shadowRoot?.querySelector('.empty-state'));
    await el.updateComplete;
    expect((el as any).showOnboardingDialog).to.equal(false);

    agentItems = [makeAgent('agent-1', 'Claude Code Workspace', 'claude_code')];
    const reset = el.shadowRoot!.querySelector(
      '[data-empty="filtered"] sl-button'
    ) as HTMLElement;
    expect(reset.textContent?.trim()).to.equal('Reset filters');
    reset.click();
    await waitUntil(() =>
      (el.shadowRoot?.textContent || '').includes('Claude Code Workspace')
    );
    expect(JSON.parse(localStorage.getItem('preloopAgentKindsHidden')!)).to.eql(
      ['flows']
    );
  });

  it('opens onboarding and shows first-run actions only with no agents and no filters', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'list');
    agentItems = [];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitUntil(() => !!el.shadowRoot?.querySelector('[data-empty]'));
    await el.updateComplete;

    expect((el as any).showOnboardingDialog).to.equal(true);
    const empty = el.shadowRoot!.querySelector('[data-empty="first-run"]')!;
    expect(empty.textContent).to.contain('No agents connected yet');
    expect(empty.textContent).to.not.contain('query');
    const actions = [...empty.querySelectorAll('sl-button')].map((button) =>
      button.textContent?.trim()
    );
    expect(actions).to.deep.equal([
      'Onboard existing agent',
      'Deploy new agent',
    ]);

    // A refresh can see the new registration before the one-time key arrives.
    agentItems = [makeAgent('new-agent', 'New agent', 'custom')];
    await (el as any).loadAgents();
    expect((el as any).showOnboardingDialog).to.equal(true);
  });

  it('returns focus to the page after Escape from Add an agent', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    await el.openConsoleForm({
      id: 'agent.add',
      signal: new AbortController().signal,
    });
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector<any>(
      'sl-dialog[label="Onboard an existing agent"]'
    )!;
    await waitUntil(() => dialog.open);
    await dialog.hide();
    await waitUntil(() => !(el as any).showOnboardingDialog);
    await el.updateComplete;
    const active = el.shadowRoot!.activeElement as HTMLElement | null;
    expect(active?.textContent?.trim()).to.equal('Onboard existing agent');
    expect(document.activeElement === document.body).to.equal(false);
  });

  it('says how many agents exist beyond the first page and loads more', async () => {
    const all = Array.from({ length: 60 }, (_, index) =>
      makeAgent(`agent-${index}`, `Agent ${index}`, 'claude_code')
    );
    const requested: { limit: number; offset: number }[] = [];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/api/v1/agents') {
        const offset = Number(url.searchParams.get('offset') ?? 0);
        const limit = Number(url.searchParams.get('limit') ?? 20);
        requested.push({ limit, offset });
        return new Response(
          JSON.stringify({
            query: null,
            status: 'all',
            total: all.length,
            limit,
            offset,
            items: all.slice(offset, offset + limit),
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return defaultFetch(input);
    });

    // Observe the real reads before connection and Lit's click binding.
    const el = document.createElement('agents-view') as AgentsView;
    const firstPage = sinon.spy(el['loadAgents']);
    const nextPage = sinon.spy(el['loadMoreAgents']);
    el['loadAgents'] = firstPage;
    el['loadMoreAgents'] = nextPage;
    await fixture(html`${el}`);
    expect(firstPage.calledOnce).to.equal(true);
    await firstPage.firstCall.returnValue;
    await waitForAgents(el);
    const count = () =>
      el.shadowRoot
        ?.querySelector('list-toolbar [slot="count"]')
        ?.textContent?.trim();
    expect(count()).to.equal('50 of 60 agents');
    expect(requested).to.have.length(1);

    const more = el.shadowRoot!.querySelector(
      '.load-more sl-button'
    ) as HTMLElement;
    expect(more.textContent?.trim()).to.equal('Load more agents');
    more.click();
    expect(nextPage.calledOnce).to.equal(true);
    await nextPage.firstCall.returnValue;
    await el.updateComplete;
    expect(count()).to.equal('60 agents');
    expect(requested).to.deep.equal([
      { limit: 50, offset: 0 },
      { limit: 50, offset: 50 },
    ]);
    expect(el.shadowRoot!.querySelector('.load-more')).to.equal(null);
  });

  it('names the last-seen filter and titles dialogs after their buttons', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const lastSeen = el.shadowRoot!.querySelector('sl-select.last-seen-filter');
    expect(lastSeen?.getAttribute('label')).to.equal('Last seen');
    const titles = [...el.shadowRoot!.querySelectorAll('sl-dialog')].map(
      (dialog) => dialog.getAttribute('label')
    );
    expect(titles).to.include.members([
      'Onboard an existing agent',
      'Deploy a new agent',
    ]);
  });

  it('offers every kind the console can name in the kinds menu', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const labels = Array.from(
      el.shadowRoot!.querySelectorAll('sl-dropdown sl-checkbox')
    ).map((c) => c.textContent!.trim());
    for (const label of ['Copilot CLI', 'VS Code', 'Antigravity', 'Windsurf']) {
      expect(labels, label).to.include(label);
    }
    // One entry per kind: the separator-less legacy spelling is not listed.
    expect(labels.filter((l) => l === 'Gemini CLI').length).to.equal(1);
  });

  it('says when a remembered kind filter is narrowing the list', async () => {
    localStorage.setItem('preloopAgentKindsHidden', JSON.stringify(['codex']));
    agentItems = [makeAgent('agent-a', 'Alpha', 'claude_code')];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const notice = el.shadowRoot!.querySelector(
      '[data-testid="agents-kind-filter-notice"]'
    ) as HTMLElement;
    expect(notice, 'kind filter notice').to.exist;
    expect(notice.textContent).to.match(/hiding 1 agent kind/i);
    (notice.querySelector('button') as HTMLButtonElement).click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="agents-kind-filter-notice"]')
    ).to.not.exist;
    expect(localStorage.getItem('preloopAgentKindsHidden')).to.equal('[]');
  });

  it('keeps kinds added after a legacy saved filter visible (claude_desktop)', async () => {
    // A selected-list persisted before claude_desktop existed must not hide it.
    localStorage.setItem(
      'preloopAgentKinds',
      JSON.stringify(['claude_code', 'codex'])
    );
    agentItems = [
      makeAgent('agent-desktop', 'My Claude Desktop', 'claude_desktop'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);

    await waitForAgents(el);

    const agentUrls = fetchStub
      .getCalls()
      .map((call) =>
        typeof call.args[0] === 'string'
          ? call.args[0]
          : call.args[0].toString()
      )
      .filter(
        (url: string) =>
          url.startsWith('/api/v1/agents') &&
          // The "Not yet governed" panel has its own call.
          !url.startsWith('/api/v1/agents/discovery-')
      );
    expect(agentUrls.length).to.be.greaterThan(0);
    for (const url of agentUrls) {
      expect(decodeURIComponent(url)).to.contain('claude_desktop');
    }

    const text = el.shadowRoot?.textContent || '';
    expect(text).to.contain('My Claude Desktop');
  });

  it('surfaces the unverified badge on the list when validation was throttled', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        live_validation_passed: null,
        live_validation_status: 'throttled',
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Live check throttled, unverified');
    const badge = el.shadowRoot?.querySelector('sl-badge.validation-badge');
    expect(badge?.getAttribute('variant')).to.equal('warning');
  });

  it('surfaces the unverified badge on the list while usage confirmation is pending', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        live_validation_passed: false,
        live_validation_status: 'usage_pending',
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Gateway responded, usage unverified');
    const badge = el.shadowRoot?.querySelector('sl-badge.validation-badge');
    expect(badge?.getAttribute('variant')).to.equal('warning');
  });

  it('reports a completed timeout as unverified rather than pending', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        live_validation_passed: false,
        live_validation_status: 'timeout',
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    expect((el.shadowRoot?.textContent || '').replace(/\s+/g, ' ')).to.contain(
      'Live check timed out, unverified'
    );
    expect(el.shadowRoot?.textContent).not.to.contain('Live check pending');
  });

  it('surfaces a red badge on the list when validation failed', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        live_validation_passed: false,
        live_validation_status: 'failed',
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    // A failed live check IS the status, so it shows once as the status chip
    // rather than twice (status plus a second red badge saying the same).
    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Live check failed');
    expect(el.shadowRoot?.querySelector('sl-badge.validation-badge')).to.not
      .exist;
    const chip = el.shadowRoot?.querySelector(
      '.identity-badges sl-badge.status-chip'
    );
    expect(chip?.textContent?.trim()).to.equal('Live check failed');
    expect(chip?.getAttribute('variant')).to.equal('warning');
    expect(chip?.classList.contains('solid')).to.be.false;
  });

  it('suppresses the validation badge when the live check passed', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    // Default makeAgent fixture has live_validation_status: 'passed'.
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    expect(el.shadowRoot?.querySelector('sl-badge.validation-badge')).to.not
      .exist;
    expect(el.shadowRoot?.textContent).to.not.contain('Live validated');
  });

  it('shows the red model-traffic-failing strip when every request failed', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-1', 'Broken Claude', 'claude_code'),
        total_requests: 21,
        successful_requests: 0,
        failed_requests: 21,
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const strip = el.shadowRoot?.querySelector('.model-traffic-failing');
    expect(strip, 'failing strip renders').to.exist;
    expect(strip?.textContent?.replace(/\s+/g, ' ')).to.contain(
      'Model traffic failing: see latest session'
    );
    const link = strip?.querySelector('a');
    expect(link?.getAttribute('href')).to.contain(
      '/console/runtime-sessions?sessionId=runtime-session-agent-1'
    );
  });

  it('keeps the strip off below the 5-request threshold and on mixed outcomes', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      {
        ...makeAgent('agent-few', 'New Agent', 'claude_code'),
        total_requests: 3,
        successful_requests: 0,
        failed_requests: 3,
      },
      {
        ...makeAgent('agent-mixed', 'Mixed Agent', 'codex'),
        total_requests: 10,
        successful_requests: 4,
        failed_requests: 6,
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    expect(el.shadowRoot?.querySelector('.model-traffic-failing')).to.not.exist;
  });

  it('fits the default columns in the card with the kebab inside', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const table = el.shadowRoot?.querySelector('table.agents-table');
    // Fixed-content columns declare their width on the header.
    const widths = Array.from(table?.querySelectorAll('thead th') || []).map(
      (th) => (th as HTMLElement).style.width
    );
    expect(widths.slice(2, 8)).to.deep.equal([
      '144px',
      '110px',
      '94px',
      '136px',
      '160px',
      '128px',
    ]);

    const actionsCell = table?.querySelector('tbody td.actions-cell');
    expect(actionsCell, 'the actions cell renders').to.exist;
    const tableRight = table!.getBoundingClientRect().right;
    const cellRight = actionsCell!.getBoundingClientRect().right;
    expect(cellRight, 'kebab column is not clipped').to.be.at.most(
      tableRight + 1
    );

    const name = table?.querySelector('tbody .agent-cell a.row-link');
    expect(getComputedStyle(name!).whiteSpace).to.equal('nowrap');
  });

  it('keeps the kebab button inside its own cell', async () => {
    // Measured against the real tokens: without them the button renders at
    // less than half its size and a column that clips it looks roomy.
    await loadShoelaceTokens();

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cell = el.shadowRoot?.querySelector<HTMLElement>(
      'table.agents-table tbody td.actions-cell'
    );
    expect(cell, 'the actions cell renders').to.exist;

    const kebab = cell
      ?.querySelector('resource-actions')
      ?.shadowRoot?.querySelector<HTMLElement>('sl-dropdown > sl-button');
    expect(kebab, 'the kebab trigger renders').to.exist;

    const cellBox = cell!.getBoundingClientRect();
    const buttonBox = kebab!.getBoundingClientRect();

    expect(buttonBox.width, 'the kebab has its real width').to.be.greaterThan(
      30
    );
    expect(
      buttonBox.left,
      'the kebab is not cut off the left edge of its cell'
    ).to.be.at.least(cellBox.left);
    expect(
      buttonBox.right,
      'the kebab is not cut off the right edge of its cell'
    ).to.be.at.most(cellBox.right);
  });

  it('offers Talk in the list kebab only for agents with Agent Control', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Mini', 'openclaw'),
        control_state: 'plugin_connected',
        control_enabled: true,
        control_online: true,
        control_capabilities: ['send_text_prompt'],
      },
      makeAgent('agent-2', 'Claude Desktop', 'claude_desktop'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const rows = Array.from(
      el.shadowRoot?.querySelectorAll('table.agents-table tbody tr') || []
    );
    const menuFor = (name: string) => {
      const row = rows.find((candidate) =>
        (candidate.textContent || '').includes(name)
      );
      return row?.querySelector('resource-actions') as HTMLElement & {
        actions: Array<Record<string, unknown>>;
      };
    };

    const connected = menuFor('Mini');
    const talk = connected.actions.find((action) => action.id === 'talk');
    expect(talk, 'the connected agent can be talked to').to.exist;
    expect(talk!.label).to.equal('Talk');
    expect(talk!.disabled).to.equal(false);
    expect(connected.actions[0].id, 'Talk leads the menu').to.equal('talk');

    expect(
      menuFor('Claude Desktop').actions.some((action) => action.id === 'talk'),
      'a runtime without Agent Control gets no Talk item'
    ).to.equal(false);
  });

  it('shows only the model alias, with the full model text in the title', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        ai_model_id: 'model-1',
        configured_model_alias: 'preloop/deepseek/deepseek-chat',
      },
    ];
    fetchStub.withArgs(sinon.match(/\/api\/v1\/ai-models/)).resolves(
      new Response(
        JSON.stringify([
          {
            id: 'model-1',
            name: 'OpenClaw preloop/deepseek/deepseek-chat',
            provider_name: 'deepseek',
            model_identifier: 'deepseek-chat',
            created_at: '2026-03-01T00:00:00Z',
          },
        ]),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      )
    );

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    // Model is one column the picker turns on.
    el.agentTable.setVisible('model', true);
    await el.updateComplete;
    await (
      el.shadowRoot!.querySelector('data-table') as HTMLElement & {
        updateComplete: Promise<unknown>;
      }
    ).updateComplete;

    const cell = el.shadowRoot?.querySelector('tbody td.model-cell');
    expect(cell?.textContent?.trim()).to.equal(
      'preloop/deepseek/deepseek-chat'
    );
    expect(cell?.getAttribute('title')).to.contain(
      'OpenClaw preloop/deepseek/deepseek-chat'
    );
    el.agentTable.resetColumns();
  });

  it('keeps last seen relative to ninety days and absolute after it', async () => {
    const now = Date.now();
    const tenDaysAgo = new Date(now - 10 * 86400000).toISOString();
    const twoHundredDaysAgo = new Date(now - 200 * 86400000).toISOString();
    agentItems = [
      {
        ...makeAgent('agent-1', 'Recent agent', 'claude_code'),
        last_seen_at: tenDaysAgo,
        last_activity_at: tenDaysAgo,
        is_active_now: false,
        activity_status: 'idle',
      },
      {
        ...makeAgent('agent-2', 'Stale agent', 'claude_code'),
        last_seen_at: twoHundredDaysAgo,
        last_activity_at: twoHundredDaysAgo,
        is_active_now: false,
        activity_status: 'idle',
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const lastSeen = Array.from(
      el.shadowRoot?.querySelectorAll('tbody tr') || []
    ).map((row) => row.querySelector('td.last-seen-cell')?.textContent?.trim());
    expect(lastSeen).to.contain('10d ago');
    expect(lastSeen).to.contain(
      new Date(twoHundredDaysAgo).toLocaleDateString()
    );
  });

  it('still reads relative at 45 days, like the Overview inventory', async () => {
    const fortyFiveDaysAgo = new Date(Date.now() - 45 * 86400000).toISOString();
    agentItems = [
      {
        ...makeAgent('agent-1', 'Quiet agent', 'claude_code'),
        last_seen_at: fortyFiveDaysAgo,
        last_activity_at: fortyFiveDaysAgo,
        is_active_now: false,
        activity_status: 'idle',
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const listCell = el
      .shadowRoot!.querySelector('tbody tr')!
      .querySelector('td.last-seen-cell')!
      .textContent?.trim();
    expect(listCell).to.equal('6w ago');

    localStorage.setItem('preloop.agents.view_mode', 'cards');
    const cards = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(cards);
    const cardText =
      cards.shadowRoot!.querySelector('.cards')!.textContent || '';
    expect(cardText).to.contain('6w ago');
    expect(cardText).to.contain('Last seen');
    expect(cardText).to.contain('Estimated spend');
  });

  it('counts the rows the filters matched next to the view switcher', async () => {
    agentItems = [
      makeAgent('agent-1', 'One', 'claude_code'),
      makeAgent('agent-2', 'Two', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    expect(
      el.shadowRoot
        ?.querySelector('list-toolbar [slot="count"]')
        ?.textContent?.trim()
    ).to.equal('2 agents');
  });

  // B-02: the list's numbers are lifetime totals and the page says so next
  // to the count, not only in the column tooltips.
  it('states that the list totals cover all time', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const window = el.shadowRoot!.querySelector(
      '[data-testid="agents-usage-window"]'
    );
    expect(window?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      '· all time'
    );
    expect(window?.getAttribute('slot')).to.equal('count');
  });

  for (const [mode, selector] of [
    ['list', 'table.agents-table tbody tr'],
    ['cards', '.agent-card'],
    ['canvas', '.agent-node'],
  ]) {
    it(`reads legacy and nullable agent spend in ${mode}`, async () => {
      const row = makeAgent('example', 'Example', 'custom');
      agentItems = [row];
      localStorage.setItem('preloop.agents.view_mode', mode);
      const view = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitForAgents(view);
      const text = () => view.shadowRoot!.querySelector(selector)!.textContent!;
      expect(text()).to.contain('$0.42');
      const cases: [Record<string, unknown>, string][] = [
        [{ estimated_cost: 0, cost_unpriced_requests: 0 }, '$0.00'],
        [{ estimated_cost: 0.25, cost_unpriced_requests: 1 }, '≥ $0.25'],
        [{ estimated_cost: null, cost_unpriced_requests: 3 }, 'Unpriced'],
        [{ estimated_cost: null, cost_unpriced_requests: null }, 'Unchecked'],
        [{ estimated_cost: 0, usage_computed: false }, 'Not read'],
        [{ estimated_cost: undefined }, '—'],
        [{ estimated_cost: 7, cost_withheld: true }, 'Withheld'],
        [{ id: row.id, display_name: 'Example', is_shared: true }, 'Shared'],
      ];
      for (const [fields, label] of cases) {
        agentItems = [fields.is_shared ? fields : { ...row, ...fields }];
        await (view as any).loadAgents();
        await view.updateComplete;
        const spend = (view as any).getListRows()[0].spend;
        if (label === 'Shared' || label === 'Withheld')
          expect(spend.kind).to.equal('withheld');
        else if (label === 'Not read') expect(spend.kind).to.equal('unknown');
        else if (label === 'Unchecked')
          expect(spend).to.deep.equal({ kind: 'unpriced', count: null });
        else expect(text()).to.contain(label);
        if (!label.includes('$')) expect(text()).not.to.contain('$');
      }
    });
  }

  it('honors the current cost grant independently of a supplied amount', async () => {
    const cache = new ConsoleReadCache({
      account: 'example',
      person: 'member',
      effectivePerson: 'member',
      scope: 'example',
      accessRevision: 'reader',
    });
    setConsoleSession({ enabled: false, permissions: ['view_agents'], cache });
    try {
      agentItems[0].subscription_usage_computed = true;
      agentItems[0].subscription_usage = null;
      const element = await fixture<AgentsView>(
        html`<agents-view></agents-view>`
      );
      await waitForAgents(element);
      const row = element.shadowRoot!.querySelector(
        'table.agents-table tbody tr'
      )!;
      expect((element as any).getListRows()[0].spend.kind).to.equal('withheld');
      expect(row.textContent).not.to.contain('$');
    } finally {
      setConsoleSession(null);
    }
  });

  it('applies a newer refusal on an overlapping page and clears denied reads', async () => {
    const original = agentItems[0];
    const page = (items: unknown[]) =>
      Response.json({ items, total: 3, limit: 1, offset: 0 });
    let calls = 0;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (new URL(String(input), location.origin).pathname !== '/api/v1/agents')
        return defaultFetch(input);
      if (++calls === 1) return page([original]);
      if (calls === 2)
        return page([
          { ...original, cost_withheld: true },
          makeAgent('second', 'Example', 'custom'),
        ]);
      return new Response('{}', { status: 403 });
    });
    const element = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitForAgents(element);
    const view = element as any;
    const scope = await getConsoleSnapshotScope();
    writeConsoleSnapshot(scope, 'agents-list-v1:all', { items: [original] });
    await view.loadMoreAgents();
    for (const version of ['v1', 'v2'])
      expect(
        readConsoleSnapshot(scope, 'agents-list-' + version + ':all')
      ).to.equal(null);
    await element.updateComplete;
    expect(view.getListRows()).to.have.length(2);
    expect(view.getListRows()[0].spend.kind).to.equal('withheld');
    expect(view.agents.items[0].estimated_cost).to.equal(null);
    await view.loadMoreAgents();
    await element.updateComplete;
    expect(view.agents).to.equal(null);
  });

  it('discards subscription amounts on refusal before another partial read', async () => {
    agentItems[0].subscription_usage_computed = true;
    agentItems[0].subscription_usage = null;
    const element = await fixture<AgentsView>(
      html`<agents-view></agents-view>`
    );
    await waitForAgents(element);
    const estimate = () =>
      element.shadowRoot!.querySelector(
        '[data-testid="without-subscriptions"]'
      );
    expect(estimate()?.textContent).to.contain('$0.42');
    for (const cost_withheld of [true, false]) {
      Object.assign(agentItems[0], {
        cost_withheld,
        estimated_cost: 5,
        subscription_usage_computed: cost_withheld,
      });
      await (element as any).loadAgents();
      await element.updateComplete;
      expect(estimate()).to.equal(null);
    }
  });

  it('shows stored subscription pricing in a separate column after metered spend', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Claude Code Workspace', 'claude_code'),
        estimated_cost: 0.42,
        subscription_usage_computed: true,
        subscription_usage: {
          request_count: 2,
          prompt_tokens: 2000,
          completion_tokens: 200,
          total_tokens: 2200,
          api_equivalent_cost: 0.5,
          api_equivalent_cost_is_estimate: true,
          covered_requests: 1,
          coverage: 0.5,
          billed: null,
          billed_available: false,
        },
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const row = el.shadowRoot!.querySelector('table.agents-table tbody tr')!;
    const estimate = row.querySelector('[data-testid="without-subscriptions"]');
    expect(estimate?.querySelector('[aria-hidden]')?.textContent).to.equal(
      '≥ $0.92'
    );
    expect(estimate?.textContent).to.contain('at least $0.92');
    expect(estimate?.getAttribute('title')).to.contain('1 of 2');
    const spendCell = Array.from(row.querySelectorAll('td')).find(
      (cell) => cell.textContent?.trim() === '$0.42'
    );
    expect(estimate?.closest('td')).to.equal(spendCell?.nextElementSibling);
    expect(row.textContent).to.contain('$0.42');
  });

  it('retains a labeled previous subscription estimate through partial reads and replaces it with real zero', async () => {
    agentItems = [
      {
        ...makeAgent('agent-1', 'Example Agent', 'codex'),
        estimated_cost: 0.42,
        subscription_usage_computed: true,
        subscription_usage: {
          request_count: 1,
          covered_requests: 1,
          api_equivalent_cost: 0.5,
        },
      },
    ];
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    const estimate = () =>
      el.shadowRoot!.querySelector('[data-testid="without-subscriptions"]');
    expect(estimate()?.textContent?.trim()).to.equal('$0.92');
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (input.toString().startsWith('/api/v1/agents')) await held;
      return defaultFetch(input);
    });
    agentItems = [
      {
        ...makeAgent('agent-1', 'Example Agent', 'codex'),
        estimated_cost: 9,
        subscription_usage_computed: false,
      },
    ];
    const refresh = (el as any).loadAgents();
    try {
      await el.updateComplete;
      expect(estimate()?.textContent).to.contain('$0.92');
      // Muted with the reason in the title, not a "previous" word that
      // truncates to "pre…" in the cell (visual-3).
      expect(estimate()?.classList.contains('stale')).to.be.true;
      // Still said in text for screen readers, not by colour alone.
      expect(
        estimate()?.querySelector('.visually-hidden')?.textContent
      ).to.contain('previous read');
    } finally {
      release();
    }
    await refresh;
    await el.updateComplete;
    expect(estimate()?.textContent).to.contain('$0.92');
    expect(estimate()?.classList.contains('stale')).to.be.true;
    expect(estimate()?.getAttribute('title')).to.contain(
      'previous successful read'
    );
    // A nominally computed response missing the block is still partial.
    agentItems[0].subscription_usage_computed = true;
    await (el as any).loadAgents();
    await el.updateComplete;
    expect(estimate()?.textContent).to.contain('$0.92');
    expect(estimate()?.classList.contains('stale')).to.be.true;
    // No subscription traffic cannot confirm the price of earlier requests.
    agentItems[0].estimated_cost = 0;
    agentItems[0].subscription_usage = null;
    await (el as any).loadAgents();
    await el.updateComplete;
    expect(estimate()).to.not.exist;
    // Explicit coverage makes the reported zero a measured amount.
    agentItems[0].cost_unpriced_requests = 0;
    await (el as any).loadAgents();
    await el.updateComplete;
    expect(estimate()?.textContent?.trim()).to.equal('$0.00');
    agentItems[0].subscription_usage_computed = false;
    await (el as any).loadAgents();
    await el.updateComplete;
    expect(estimate()?.textContent).to.contain('$0.00');
    expect(estimate()?.classList.contains('stale')).to.be.true;
    // Sign-out/account changes cannot lend a previous account's value.
    invalidateApiCaches();
    await waitUntil(() => !!(el as any).agents && !(el as any).loading);
    await el.updateComplete;
    expect(estimate()).to.not.exist;
  });

  it('automatically replaces an in-flight list read after auth cache invalidation', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let reads = 0;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const response = await defaultFetch(input);
      if (input.toString().startsWith('/api/v1/agents') && ++reads === 1)
        await gate;
      return response;
    });
    const obsolete = (el as any).loadAgents();
    await waitUntil(() => reads === 1);
    agentItems = [makeAgent('agent-2', 'Fresh identity', 'codex')];
    try {
      window.dispatchEvent(new CustomEvent('auth-change'));
      await waitUntil(
        () =>
          (el as any).agents?.items[0]?.id === 'agent-2' && !(el as any).loading
      );
    } finally {
      release();
    }
    await obsolete;
    expect((el as any).agents.items[0].id).to.equal('agent-2');
    expect((el as any).loading).to.equal(false);
  });

  for (const [label, computed, requests, expected] of [
    ['no subscription traffic', true, 0, '$0.42'],
    ['unpriced subscription traffic', true, 1, 'No estimate'],
    ['totals not ready', false, 1, null],
  ] as const) {
    it(`shows an honest separate estimate for ${label}`, async () => {
      agentItems = [
        {
          ...makeAgent('agent-1', 'Example Agent', 'codex'),
          estimated_cost: 0.42,
          subscription_usage_computed: computed,
          subscription_usage: {
            request_count: requests,
            prompt_tokens: 100,
            completion_tokens: 10,
            total_tokens: 110,
            api_equivalent_cost: 0,
            api_equivalent_cost_is_estimate: true,
            covered_requests: 0,
            coverage: 0,
            billed: null,
            billed_available: false,
          },
        },
      ];
      const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
      await waitForAgents(el);
      const estimate = el.shadowRoot!.querySelector(
        '[data-testid="without-subscriptions"]'
      );
      if (expected === null) expect(estimate).to.not.exist;
      else expect(estimate?.textContent?.trim()).to.equal(expected);
    });
  }

  it('labels the header actions by what they do', async () => {
    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const labels = Array.from(
      el.shadowRoot?.querySelectorAll('view-header sl-button') || []
    ).map((button) => button.textContent?.trim());
    expect(labels).to.deep.equal([
      'Deploy new agent',
      'Onboard existing agent',
    ]);
  });

  it('explains the dashed unmanaged nodes in the canvas legend', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'canvas');

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const legend = el.shadowRoot?.querySelector('.canvas-legend');
    expect(legend, 'canvas legend renders').to.exist;
    const items = Array.from(
      legend?.querySelectorAll('.legend-item') || []
    ).map((item) => item.textContent?.replace(/\s+/g, ' ').trim());
    expect(items).to.have.length(3);
    expect(items[2]).to.contain('Unmanaged (dashed gray)');
  });

  it('pauses every selected agent from the bulk bar after naming them', async () => {
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
      makeAgent('agent-3', 'Gamma runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    // The bar is in the toolbar's row from the first paint, hidden: it is
    // the row's other occupant, not something inserted on the first click.
    const idleBar = el.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(idleBar, 'the bar shares the toolbar row').to.exist;
    expect(getComputedStyle(idleBar).visibility).to.equal('hidden');

    // x on the focused row, then shift+X three rows down: two keys, three agents.
    const rowLink = (id: string) =>
      el.shadowRoot!.querySelector<HTMLElement>(
        `tr[data-selection-id="${id}"] a.row-link`
      )!;
    const press = (id: string, key: string, shiftKey = false) =>
      rowLink(id).dispatchEvent(
        new KeyboardEvent('keydown', {
          key,
          shiftKey,
          bubbles: true,
          composed: true,
          cancelable: true,
        })
      );

    const order = Array.from(
      el.shadowRoot!.querySelectorAll('tbody tr[data-selection-id]')
    ).map((row) => row.getAttribute('data-selection-id')!);
    press(order[0], 'x');
    await el.updateComplete;
    press(order[2], 'X', true);
    await el.updateComplete;

    expect(Array.from(el.selection.selectedIds).sort()).to.deep.equal([
      'agent-1',
      'agent-2',
      'agent-3',
    ]);
    const bar = el.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(
      el
        .shadowRoot!.querySelector(`tr[data-selection-id="${order[1]}"]`)!
        .getAttribute('aria-selected')
    ).to.equal('true');
    expect(bulkCountText(bar)).to.contain('3 selected');
    expect(getComputedStyle(bar).visibility).to.equal('visible');

    // Decommission stays a destructive action here too (DESIGN.md).
    const decommission = (await bulkActionButton(bar, 'decommission'))!;
    expect(decommission.getAttribute('variant')).to.equal('danger');
    expect(decommission.hasAttribute('outline')).to.equal(true);

    const pause = (await bulkActionButton(bar, 'suspend'))!;
    pause.click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await (dialog as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialogText = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(dialogText).to.contain('Pause 3 agents?');
    expect(dialogText).to.contain('Alpha runner, Beta runner, Gamma runner');

    const patches = () =>
      fetchStub
        .getCalls()
        .filter((call) => (call.args[1] as RequestInit)?.method === 'PATCH');
    expect(
      patches().length,
      'nothing moves before the operator agrees'
    ).to.equal(0);

    const confirm = Array.from(
      dialog.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
    ).find((button) => button.textContent?.trim() === 'Pause')!;
    await (confirm as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    confirm.dispatchEvent(new MouseEvent('click', { bubbles: true }));

    await waitUntil(() => patches().length === 3, 'not every agent was paused');
    expect(
      patches()
        .map((call) => String(call.args[0]))
        .sort()
    ).to.deep.equal([
      '/api/v1/agents/agent-1',
      '/api/v1/agents/agent-2',
      '/api/v1/agents/agent-3',
    ]);
    expect(
      JSON.parse(String((patches()[0].args[1] as RequestInit).body))
    ).to.deep.equal({
      lifecycle_action: 'suspend',
      reason: 'Manually paused from managed agents view',
    });

    await waitUntil(
      () => el.selection.count === 0,
      'selection survived the run'
    );
    resetConfirmDialogForTests();
  });

  it('never moves the table when a selection comes and goes', async () => {
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
      makeAgent('agent-3', 'Gamma runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    // What the founder reported: the table was pushed down the moment a row
    // was picked, so the row moved out from under the pointer that picked it.
    const tableTop = () =>
      el
        .shadowRoot!.querySelector('table.agents-table')!
        .getBoundingClientRect().top;
    const settle = async () => {
      await el.updateComplete;
      await nextFrame();
    };
    const before = tableTop();

    el.selection.toggle('agent-1');
    await settle();
    expect(tableTop(), 'one row selected').to.equal(before);

    el.selection.toggleAll(true);
    await settle();
    expect(tableTop(), 'every row selected').to.equal(before);

    el.selection.clear();
    await settle();
    expect(tableTop(), 'selection cleared').to.equal(before);
  });

  it('never moves the cards either: they share the toolbar swap', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cardsTop = () =>
      el.shadowRoot!.querySelector('.cards')!.getBoundingClientRect().top;
    const before = cardsTop();

    el.selection.toggle('agent-1');
    await el.updateComplete;
    await nextFrame();
    expect(cardsTop(), 'one card selected').to.equal(before);

    el.selection.clear();
    await el.updateComplete;
    await nextFrame();
    expect(cardsTop(), 'selection cleared').to.equal(before);
  });

  it('gives the search text and the filters back when the selection clears', async () => {
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const toolbar = el.shadowRoot!.querySelector('list-toolbar')!;
    const search = toolbar.shadowRoot!.querySelector<
      HTMLElement & { value: string }
    >('sl-input.search-input')!;
    const waitForFilteredAgent = async (lastSeenFiltered: boolean) => {
      await waitUntil(
        () =>
          fetchStub.getCalls().some((call) => {
            const url = new URL(String(call.args[0]), window.location.origin);
            return (
              url.pathname === '/api/v1/agents' &&
              url.searchParams.get('query') === 'alpha' &&
              url.searchParams.has('last_seen_after') === lastSeenFiltered
            );
          }) &&
          !el['loading'] &&
          el.selection.order.includes('agent-1'),
        'the filtered agent became selectable'
      );
      await el.updateComplete;
    };

    search.value = 'alpha';
    search.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await waitForFilteredAgent(false);

    const lastSeen = toolbar.querySelector<HTMLElement & { value: string }>(
      'sl-select'
    )!;
    lastSeen.value = 'last_24_hours';
    lastSeen.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await waitForFilteredAgent(true);

    el.selection.toggle('agent-1');
    await el.updateComplete;
    await nextFrame();
    expect(
      toolbar.hasAttribute('selecting'),
      'selection toolbar active'
    ).to.equal(true);
    expect(getComputedStyle(search).visibility).to.equal('hidden');

    // Escape is the way out, and the toolbar comes back exactly as it was:
    // the filters were hidden, not unmounted.
    el.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Escape',
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await el.updateComplete;
    await nextFrame();

    expect(el.selection.count).to.equal(0);
    expect(toolbar.hasAttribute('selecting')).to.equal(false);
    expect(getComputedStyle(search).visibility).to.equal('visible');
    expect(search.value, 'search text survived').to.equal('alpha');
    expect(lastSeen.value, 'the filter survived').to.equal('last_24_hours');
  });

  it('offers select all and counts out loud from the bar it docks in', async () => {
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
      makeAgent('agent-3', 'Gamma runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    el.selection.toggle('agent-1');
    await el.updateComplete;
    await nextFrame();

    const bar = el.shadowRoot!.querySelector('list-bulk-bar')!;
    const toolbar = bar.shadowRoot!.querySelector('[role="toolbar"]')!;
    expect(toolbar.getAttribute('aria-label')).to.equal('Agent bulk actions');
    const live = bar.shadowRoot!.querySelector('[aria-live="polite"]')!;
    expect(live.textContent).to.contain('1 selected');

    const selectAll = bar.shadowRoot!.querySelector<HTMLElement>(
      'sl-button[data-action="select-all"]'
    )!;
    expect(selectAll.textContent!.trim()).to.equal('Select all 3');
    selectAll.click();
    await el.updateComplete;
    expect(el.selection.count).to.equal(3);
  });

  it('leaves no bulk bar over the canvas after switching views', async () => {
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    el.selection.toggle('agent-1');
    el.selection.toggle('agent-2');
    await el.updateComplete;

    expect(
      bulkCountText(el.shadowRoot!.querySelector('list-bulk-bar')!)
    ).to.contain('2 selected');

    const toolbar = el.shadowRoot!.querySelector('list-toolbar')!;
    const canvasButton = Array.from(
      toolbar.shadowRoot!.querySelectorAll<HTMLElement>(
        'sl-button-group sl-button[data-view]'
      )
    ).find((button) => button.getAttribute('data-view') === 'canvas')!;
    canvasButton.click();
    await el.updateComplete;
    // The toolbar and the swap inside it update after their host does.
    await nextFrame();

    // One pass, not two: the canvas has no checkboxes, so the bar has to be
    // gone in the same frame that painted the canvas.
    expect(el.selection.count).to.equal(0);
    expect(el.shadowRoot!.querySelector('table.agents-table')).to.not.exist;
    const bar = el.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(
      getComputedStyle(bar).visibility,
      'a dead bulk bar is still on screen'
    ).to.equal('hidden');
    expect(
      el.shadowRoot!.querySelector('list-toolbar')!.hasAttribute('selecting')
    ).to.equal(false);
  });

  it('paints one card per selectable row, none for a deduplicated agent', async () => {
    localStorage.setItem('preloop.agents.view_mode', 'cards');
    // Flows are hidden by default; this list shows them, which is when an
    // agent can be the session behind a flow.
    localStorage.setItem('preloopAgentKindsHidden', '[]');
    agentItems = [
      makeAgent('agent-1', 'Alpha runner', 'claude_code'),
      makeAgent('agent-2', 'Beta runner', 'claude_code'),
    ];
    // Alpha is the session behind flow-1, so the flow's card represents it and
    // the list deduplicates it away. A card for it would carry a checkbox
    // whose id the selection prunes on the next pass: a tick that undoes
    // itself.
    (agentItems[0] as Record<string, unknown>).session_source_id = 'flow-1';
    flowItems = [
      {
        id: 'flow-1',
        name: 'Nightly report',
        flow_status: 'active',
        is_enabled: true,
        owner_username: 'ops',
        ai_model_id: null,
        description: '',
        execution_stats: {},
      },
    ];

    const el = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitForAgents(el);

    const cardIds = Array.from(
      el.shadowRoot!.querySelectorAll('.cards sl-card.agent-card')
    ).map((card) => card.getAttribute('data-selection-id'));
    expect(cardIds).to.deep.equal(['agent-2', 'flow-1']);

    const checkboxIds = Array.from(
      el.shadowRoot!.querySelectorAll('.cards list-select-checkbox')
    ).map((box) => box.getAttribute('item-id'));
    expect(checkboxIds).to.deep.equal(['agent-2']);
    expect(
      checkboxIds.every((id) => el.selection.order.includes(id!)),
      'a card offers a checkbox for a row the selection prunes'
    ).to.equal(true);
  });
});

describe('agents list sorting (shared table columns)', () => {
  const rows = [
    makeRow({
      id: 'b',
      name: 'Beta',
      requests: 10,
      spend: 1,
      lastSeen: '2026-03-10T09:00:00Z',
      owner: 'zoe',
    }),
    makeRow({
      id: 'a',
      name: 'Alpha',
      requests: 2,
      spend: 30,
      lastSeen: '2026-03-10T11:00:00Z',
      owner: 'adam',
    }),
    makeRow({
      id: 'c',
      name: 'Gamma',
      requests: 40,
      spend: 2,
      lastSeen: null,
      owner: '',
    }),
  ];

  /** The view's own column definitions on a bare table model. */
  function sorted(
    data: AgentListRow[],
    id: string,
    dir: 'asc' | 'desc'
  ): string[] {
    const view = document.createElement('agents-view') as unknown as {
      agentColumns(): ConstructorParameters<typeof ListTable>[1]['columns'];
    };
    const table = new ListTable<AgentListRow>(
      { addController() {}, requestUpdate() {} } as never,
      {
        listId: `agents-sort-${Math.random()}`,
        getRowId: (row) => row.id,
        persist: [],
        columns: view.agentColumns() as never,
      }
    );
    table.data = data;
    table.setSorting([{ id, desc: dir === 'desc' }]);
    return table.rows.map((row) => row.id);
  }

  it('does not mutate the rows it is given', () => {
    const before = rows.map((row) => row.id);
    sorted(rows, 'agent', 'asc');
    expect(rows.map((row) => row.id)).to.deep.equal(before);
  });

  it('sorts by name in both directions', () => {
    expect(sorted(rows, 'agent', 'asc')).to.deep.equal(['a', 'b', 'c']);
    expect(sorted(rows, 'agent', 'desc')).to.deep.equal(['c', 'b', 'a']);
  });

  it('sorts numeric columns by value, not by their formatted text', () => {
    expect(sorted(rows, 'requests', 'desc')).to.deep.equal(['c', 'b', 'a']);
    expect(sorted(rows, 'spend', 'desc')).to.deep.equal(['a', 'c', 'b']);
  });

  it('sorts tokens by the total the cell states', () => {
    // The cell shows the total and nothing else, so the column sorts by the
    // total: a row whose header says 900K outranks one that says 15.5K,
    // whatever the in/out split behind them. When the payload has directions
    // and no total, the cell adds them up, and so does the sort.
    const tokenRows = [
      makeRow({
        id: 'small',
        name: 'Small',
        tokenUsage: {
          total_tokens: 15500,
          input_tokens: 12400,
        } as AgentListRow['tokenUsage'],
      }),
      makeRow({
        id: 'large',
        name: 'Large',
        tokenUsage: {
          total_tokens: 900000,
          input_tokens: 100,
        } as AgentListRow['tokenUsage'],
      }),
      makeRow({
        id: 'split',
        name: 'Split',
        tokenUsage: {
          input_tokens: 400,
          output_tokens: 100,
          total_tokens: 0,
        } as AgentListRow['tokenUsage'],
      }),
      makeRow({ id: 'none', name: 'None', tokenUsage: null }),
    ];
    expect(sorted(tokenRows, 'tokens', 'desc')).to.deep.equal([
      'large',
      'small',
      'split',
      'none',
    ]);
    expect(sorted(tokenRows, 'tokens', 'asc')).to.deep.equal([
      'none',
      'split',
      'small',
      'large',
    ]);
  });

  it('sorts last seen newest first and keeps never-seen agents last', () => {
    expect(sorted(rows, 'last_seen', 'desc')).to.deep.equal(['a', 'b', 'c']);
  });

  it('sorts owners alphabetically with unassigned agents last', () => {
    expect(sorted(rows, 'owner', 'asc')).to.deep.equal(['a', 'b', 'c']);
  });
});

describe('AgentsView declined model routing', () => {
  it('describes routing turned off at onboarding as a choice, not a gap', () => {
    const view = document.createElement('agents-view') as any;
    const agent = {
      onboarding_state: 'mcp_proxy_only',
      model_routing_disabled: true,
      total_requests: 0,
    };
    expect(view.getOnboardingLabel(agent)).to.equal('Own model login');
    expect(view.getOnboardingDescription(agent)).to.contain(
      "agent's own login"
    );
    expect(view.getOnboardingDescription(agent)).not.to.contain('still direct');
    const missing = { ...agent, model_routing_disabled: false };
    expect(view.getOnboardingLabel(missing)).to.equal('MCP only');
    expect(view.getOnboardingDescription(missing)).to.contain('still direct');
  });
});
