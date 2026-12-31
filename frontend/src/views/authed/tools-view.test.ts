import { memberToken, renewMember } from '../../test-helpers/member-token';
import {
  startTestSession,
  endTestSession,
} from '../../test-helpers/console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import type {
  ToolsEditorComponent,
  ToolWithRules,
} from '../../components/tools-editor-component';
import { setViewport } from '@web/test-runner-commands';
import { Router } from '../../router';
import { html, fixture, expect, nextFrame, waitUntil } from '@open-wc/testing';
import {
  pendingRuleSuggestions,
  rememberRuleSuggestions,
} from '../../utils/pending-rule-suggestions';
import type { LitElement } from 'lit';
import sinon from 'sinon';
import { pageTitle } from '../../utils/page-title';

import './tools-view';
import type { ToolsView } from './tools-view';
import type { MCPSetupDialog } from '../../components/mcp-setup-dialog';
import { getUserProfile, invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  currentConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';

describe('ToolsView (approvals + conditions)', () => {
  let fetchStub: sinon.SinonStub;
  let overrideAgentIds: string[];
  let accountAgents: { id: string; display_name: string }[];
  let detailAgents: Record<string, { id: string; display_name: string }>;
  let failGovernanceGet: boolean;
  let failGovernancePut: boolean;

  beforeEach(() => {
    overrideAgentIds = ['agent-override-1'];
    detailAgents = {};
    accountAgents = [
      { id: 'agent-override-1', display_name: 'Claude Code Workspace' },
    ];
    failGovernanceGet = false;
    failGovernancePut = false;
    // fetchWithAuth requires an access token to exist
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = sinon.stub(window, 'fetch');

    const tool = {
      name: 'example_tool',
      description: 'Example tool',
      source: 'builtin',
      source_id: null,
      source_name: 'Built-in',
      schema: {},
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
    };

    const defaultPolicy = {
      id: 'policy-1',
      name: 'Default',
      description: 'Default policy',
      approval_type: 'standard',
      is_default: true,
    };
    const extraPolicy = {
      id: 'policy-2',
      name: 'Security',
      description: 'Security policy',
      approval_type: 'standard',
      is_default: false,
    };

    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        // Initial ToolsView.loadData() requests
        if (
          (url.endsWith('/api/v1/tools') ||
            url.endsWith('/api/v1/tools/summary')) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify([tool]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          (url.endsWith('/api/v1/mcp-servers') ||
            url.endsWith('/api/v1/tool-sets') ||
            url.endsWith('/api/v1/upstream-connections')) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          url.endsWith('/api/v1/approval-routes?include_generated=false') &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify([defaultPolicy, extraPolicy]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.endsWith('/api/v1/features') && method === 'GET') {
          return new Response(JSON.stringify({ features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/ai-models') && method === 'GET') {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        // ToolListItem / loadCurrentUser() request
        if (url.endsWith('/api/v1/auth/users/me') && method === 'GET') {
          return new Response(JSON.stringify({ id: 'user-1' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        // Native tool approvals account-defaults card
        if (url.endsWith('/api/v1/account/governance-defaults')) {
          if (method === 'PUT') {
            if (failGovernancePut) {
              failGovernancePut = false;
              return new Response(
                JSON.stringify({ detail: 'Simulated PUT failure' }),
                { status: 500, headers: { 'Content-Type': 'application/json' } }
              );
            }
            return new Response(
              JSON.stringify({
                defaults: JSON.parse(String(init?.body)),
                override_agent_ids: [],
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } }
            );
          }
          if (failGovernanceGet) {
            failGovernanceGet = false;
            return new Response(
              JSON.stringify({ detail: 'Simulated GET failure' }),
              { status: 500, headers: { 'Content-Type': 'application/json' } }
            );
          }
          return new Response(
            JSON.stringify({
              defaults: {
                native_tool_approvals: null,
                approval_workflow_id: null,
              },
              override_agent_ids: overrideAgentIds,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        const single = url.match(/\/api\/v1\/agents\/([^/?]+)(\?|$)/);
        if (single && method === 'GET') {
          const agent = detailAgents[decodeURIComponent(single[1])];
          if (!agent) {
            return new Response(JSON.stringify({ detail: 'Not found' }), {
              status: 404,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(JSON.stringify({ agent }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/agents?') || url.endsWith('/api/v1/agents')) {
          return new Response(
            JSON.stringify({
              query: null,
              agent_kind: null,
              last_seen_after: null,
              status: 'all',
              total: accountAgents.length,
              limit: 100,
              offset: 0,
              items: accountAgents,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        // Regression path: enable approval => create tool configuration
        if (url.endsWith('/api/v1/tool-configurations') && method === 'POST') {
          return new Response(JSON.stringify({ id: 'cfg-1' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        // Saving an access rule uses the dedicated endpoint
        if (
          url.endsWith('/api/v1/tool-configurations/cfg-1/access-rules') &&
          method === 'POST'
        ) {
          return new Response(
            JSON.stringify({ id: 'rule-1', action: 'require_approval' }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${method} ${url}` }),
          {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
    );
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    window.history.replaceState({}, '', window.location.pathname);
    invalidateApiCaches();
  });

  it('labels discovery OAuth success separately from personal sign-in', async () => {
    history.replaceState({}, '', '#setup_mcp=discovery');
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    expect(el.shadowRoot!.textContent).to.contain(
      'Discovery connection saved.'
    );
  });

  it('clears personal status from the open setup dialog after inventory refusal', async () => {
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: false, assignments: [] })
      );
    fetchStub.withArgs('/api/v1/tools/summary').callsFake(async () =>
      Response.json([
        {
          source: 'mcp',
          source_id: 'calendar',
          name: 'read',
          is_enabled: true,
        },
      ])
    );
    const inventory = fetchStub.withArgs('/api/v1/mcp-servers');
    inventory.onFirstCall().resolves(
      Response.json([
        {
          id: 'calendar',
          name: 'Calendar',
          auth_type: 'oauth',
          status: 'active',
          connection_mode: 'per_member',
          connection_state: 'connected',
          member_connection_state: 'connected',
        },
      ])
    );
    inventory.onSecondCall().resolves(new Response(null, { status: 403 }));
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const root = el.shadowRoot!;
    const dialog = root.querySelector<MCPSetupDialog>('mcp-setup-dialog')!;
    await waitUntil(() => !el['toolsContextLoading']);
    root.querySelector<HTMLElement>('[data-connect-agent]')!.click();
    await waitUntil(() => dialog.open && dialog.servers.length === 1);
    await dialog.updateComplete;
    const summary = () =>
      dialog.shadowRoot!.querySelector('upstream-connections');
    expect(summary()!.shadowRoot!.textContent).to.contain('Connected');
    await (el as any).loadData();
    await el.updateComplete;
    await dialog.updateComplete;
    expect(summary()).to.be.null;
    expect(root.querySelector('upstream-connections')).to.be.null;
  });

  it('uses the personal read only for a prior server response missing member state', async () => {
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () =>
        Response.json({ id: 'user-1', account_id: 'account' })
      );
    history.replaceState(
      {},
      '',
      '/console/tools?setup=mcp&setup_service=calendar'
    );
    const server = {
      id: 'calendar',
      name: 'Calendar',
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      connection_state: 'connected',
    };
    const inventory = fetchStub.withArgs('/api/v1/mcp-servers');
    inventory.onFirstCall().resolves(Response.json([server]));
    inventory
      .onSecondCall()
      .resolves(
        Response.json([{ ...server, member_connection_state: 'disconnected' }])
      );
    inventory
      .onThirdCall()
      .resolves(Response.json([{ ...server, member_connection_state: null }]));
    const personal = fetchStub.withArgs(
      '/api/v1/upstream-connections?server_id=calendar'
    );
    personal.callsFake(async () =>
      Response.json([{ server_id: 'calendar', state: 'connected' }])
    );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const guide = () =>
      el.shadowRoot!.querySelector('mcp-connection-setup')?.shadowRoot
        ?.textContent;
    await waitUntil(() => !!guide()?.includes('Your connection'));
    expect(guide()).to.contain('Your connection · Connected');
    for (const status of ['Not connected', 'Status unavailable']) {
      await (el as any).loadData();
      await el.updateComplete;
      expect(guide()).to.contain('Your connection · ' + status);
    }
    expect(personal.calledOnce).to.be.true;
  });

  for (const modern of [false, true]) {
    it(`separates personal and discovery authority in the Tools host (new frame: ${modern})`, async () => {
      const previous = location.href;
      history.replaceState({}, '', '/console/tools');
      setNewConsoleForTest(modern);
      let manager = true;
      let denied = false;
      fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
        denied
          ? new Response(null, { status: 403 })
          : Response.json({
              id: 'viewer',
              account_id: 'workspace',
              permissions: null,
            })
      );
      fetchStub
        .withArgs('/api/v1/tool-sets/mine')
        .callsFake(async () =>
          Response.json({ can_manage: manager, assignments: [] })
        );
      fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () =>
        Response.json([
          {
            id: 'calendar',
            name: 'Calendar',
            status: 'active',
            auth_type: 'oauth',
            connection_mode: 'per_member',
            connection_state: 'connected',
            member_connection_state: 'disconnected',
          },
        ])
      );
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        const root = el.shadowRoot!;
        const editor = () =>
          root.querySelector('tools-editor-component')?.shadowRoot;
        const personal = () => editor()?.querySelector('upstream-connections');
        const discovery = () =>
          editor()?.querySelector('[data-testid=discovery-connect]');
        await waitUntil(() => !!discovery());
        manager = false;
        await (el as any).loadData();
        await el.updateComplete;
        expect(discovery()).to.be.null;
        await el['_handleConnectOAuth']('calendar');
        await el['_handleDisconnectOAuth']('calendar');
        expect(
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/calendar/oauth/'))
        ).to.be.false;
        expect(personal()?.shadowRoot!.textContent).to.contain('Sign in');
        denied = true;
        invalidateApiCaches();
        await (el as any).loadData();
        await el.updateComplete;
        expect(personal()?.shadowRoot!.querySelector('sl-button')).not.to.exist;
        expect(root.querySelector('upstream-connections')).to.be.null;
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });
  }

  for (const result of ['missing', 'denied']) {
    it(`invalidates a grant on a ${result} personal reread`, async () => {
      const server = {
        id: 'calendar',
        name: 'Calendar',
        auth_type: 'oauth',
        status: 'active',
        connection_mode: 'per_member',
        connection_state: 'connected',
        member_connection_state: 'connected',
      };
      fetchStub
        .withArgs('/api/v1/mcp-servers')
        .resolves(Response.json([server]));
      const personal = fetchStub.withArgs(
        '/api/v1/upstream-connections?server_id=calendar'
      );
      personal.callsFake(async () =>
        result === 'denied'
          ? new Response(null, { status: 403 })
          : Response.json([])
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const root = el.shadowRoot!;
      const summary = () =>
        root
          .querySelector('tools-editor-component')
          ?.shadowRoot?.querySelector('upstream-connections');
      await waitUntil(
        () => !!summary()?.shadowRoot!.textContent!.includes('Connected')
      );
      // Simulate only the follow-up read, without changing a connection.
      await (summary() as any).act(async () => undefined);
      await waitUntil(
        () =>
          !!summary()?.shadowRoot!.textContent!.includes('Status unavailable')
      );
      expect(summary()!.shadowRoot!.querySelector('sl-button')).to.be.null;
    });
  }

  // The fake poll timer does not settle response bodies or Lit updates.
  async function waitForConnection(ready: () => boolean): Promise<void> {
    for (let frame = 0; frame < 60; frame++) {
      if (ready()) return;
      await nextFrame();
    }
    throw new Error('The connection read did not settle.');
  }

  describe('Classic personal status', () => {
    const service = {
      id: 'calendar',
      name: 'Calendar',
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      connection_state: 'connected',
      member_connection_state: 'connecting',
      grant_revision: 'first',
    };
    const expired = {
      server_id: service.id,
      name: service.name,
      auth_type: service.auth_type,
      state: 'reconnect_required',
      sign_in_error: 'expired',
      can_administer: false,
      assignments: [],
    };
    let inventory: sinon.SinonStub;
    let self: sinon.SinonStub;

    beforeEach(() => {
      inventory = fetchStub.withArgs('/api/v1/mcp-servers');
      inventory.callsFake(async () => Response.json([service]));
      self = fetchStub.withArgs('/api/v1/upstream-connections');
      self.callsFake(async () => Response.json([expired]));
    });

    function panel(el: ToolsView): ShadowRoot | undefined {
      return (
        el.shadowRoot!.querySelector('upstream-connections')?.shadowRoot ??
        undefined
      );
    }

    function card(el: ToolsView): ShadowRoot | undefined {
      return (
        el
          .shadowRoot!.querySelector('tools-editor-component')
          ?.shadowRoot?.querySelector('upstream-connections')?.shadowRoot ??
        undefined
      );
    }

    function personalRow(el: ToolsView): Promise<void> {
      return waitForConnection(
        () => !!panel(el)?.querySelector('[data-server]')
      );
    }

    it('reflects the first self read without reloading, losing focus or polling a settled service', async () => {
      history.replaceState(
        {},
        '',
        '/console/tools?connect=calendar&result=connected'
      );
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await personalRow(el);
        for (const root of [panel(el), card(el)]) {
          expect(root?.textContent).to.contain('Request expired');
          expect(root?.textContent).to.contain('Retry');
        }
        expect(panel(el)?.activeElement?.getAttribute('data-server')).to.equal(
          'calendar'
        );
        expect(el['mcpServers'][0].connection_state).to.equal('connected');
        await clock.tickAsync(60000);
        expect(self.callCount).to.equal(1);
        expect(inventory.callCount).to.equal(1);
      } finally {
        clock.restore();
      }
    });

    it('keeps the confirmed status while a second service is pending', async () => {
      const other = { ...service, id: 'notes', name: 'Notes' };
      const rows = [
        expired,
        {
          ...expired,
          server_id: other.id,
          name: other.name,
          state: 'connecting',
        },
      ];
      inventory.callsFake(async () => Response.json([service, other]));
      self.onFirstCall().resolves(Response.json(rows));
      const held = sinon.promise<Response>();
      self.onSecondCall().returns(held);
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await personalRow(el);
        await clock.tickAsync(30000);
        await waitForConnection(() => self.calledTwice);
        expect(card(el)?.textContent).to.contain('Request expired');
        expect(panel(el)?.textContent).to.contain('Request expired');
        held.resolve(Response.json(rows));
        await nextFrame();
        expect(self.callCount).to.equal(2);
        expect(inventory.callCount).to.equal(2);
      } finally {
        clock.restore();
      }
    });

    it('drops the confirmed status on a refused follow-up read', async () => {
      inventory.callsFake(async () =>
        Response.json([{ ...service, member_connection_state: 'connected' }])
      );
      self
        .onFirstCall()
        .resolves(Response.json([{ ...expired, state: 'connecting' }]));
      self.onSecondCall().resolves(new Response(null, { status: 403 }));
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await personalRow(el);
        await clock.tickAsync(30000);
        await waitForConnection(
          () => !!panel(el)?.querySelector('[role=alert]')
        );
        expect(self.callCount).to.equal(2);
        expect(panel(el)?.querySelector('[data-server]')).to.be.null;
        expect(card(el)?.textContent).to.contain('Status unavailable');
        expect(card(el)?.querySelector('sl-button')).to.be.null;
      } finally {
        clock.restore();
      }
    });

    it('honors an outstanding directory refusal after the self read settles', async () => {
      const first = sinon.promise<Response>();
      const poll = sinon.promise<Response>();
      self.onFirstCall().returns(first);
      inventory.onSecondCall().returns(poll);
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitForConnection(() => self.calledOnce);
        await clock.tickAsync(30000);
        expect(inventory.callCount).to.equal(2);
        first.resolve(Response.json([expired]));
        await personalRow(el);
        poll.resolve(new Response(null, { status: 403 }));
        await waitForConnection(() => !panel(el));
        expect(!!card(el)).to.be.false;
      } finally {
        clock.restore();
      }
    });

    it('discards an initial personal read after a viewer change', async () => {
      const held = sinon.promise<Response>();
      self.onFirstCall().returns(held);
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => self.calledOnce);
      localStorage.setItem('accessToken', 'other-viewer');
      held.resolve(
        Response.json([
          {
            ...expired,
            state: 'connected',
            provider_identity: 'Private label',
          },
        ])
      );
      await nextFrame();
      expect(panel(el)?.querySelector('[data-server]')).not.to.exist;
      expect(card(el)?.textContent).not.to.contain('Connected');
    });

    it('updates only the matching member status and clears its old reason', async () => {
      inventory.callsFake(async () =>
        Response.json([
          {
            ...service,
            member_connection_state: 'reconnect_required',
            member_sign_in_error: 'expired',
          },
          { ...service, id: 'other', member_connection_state: null },
        ])
      );
      self.callsFake(async () =>
        Response.json([
          {
            ...expired,
            state: 'connected',
            provider_identity: 'Private label',
          },
          { ...expired, server_id: 'other' },
        ])
      );
      history.replaceState(
        {},
        '',
        '/console/tools?connect=calendar&result=failed'
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => panel(el)?.textContent?.includes('Private label'));
      expect(card(el)?.textContent).to.contain('Connected');
      expect(card(el)?.textContent).not.to.contain('Private label');
      expect(el['mcpServers'][0].member_sign_in_error).to.be.null;
      expect(el['mcpServers'][1].member_connection_state).to.be.null;
      expect(panel(el)?.querySelector('[data-server="other"]')).to.be.null;
    });

    for (const late of ['success', 'refusal']) {
      it(`ignores a delayed self ${late} after replacing the grant`, async () => {
        const held = sinon.promise<Response>();
        self.onFirstCall().returns(held);
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitUntil(() => self.calledOnce);
        inventory.callsFake(async () =>
          Response.json([{ ...service, grant_revision: 'second' }])
        );
        await el['loadData']();
        await waitUntil(() =>
          panel(el)?.textContent?.includes('Request expired')
        );
        held.resolve(
          late === 'refusal'
            ? new Response(null, { status: 403 })
            : Response.json([
                { ...expired, state: 'connected', grant_revision: 'first' },
              ])
        );
        await nextFrame();
        expect(panel(el)?.textContent).to.contain('Request expired');
        expect(card(el)?.textContent).to.contain('Request expired');
        expect(self.callCount).to.equal(2);
      });
    }

    it('rejects unrelated services and a different grant on the same server', async () => {
      self.callsFake(async () =>
        Response.json([
          { ...expired, server_id: 'other' },
          { ...expired, grant_revision: 'second' },
        ])
      );
      history.replaceState({}, '', '/console/tools?connect=calendar');
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(
        () => self.calledOnce && !!panel(el)?.textContent?.trim()
      );
      expect(panel(el)?.querySelector('[data-server]')).to.be.null;
      expect(card(el)?.textContent).not.to.contain('Request expired');
    });

    for (const outcome of ['failed', 'connected']) {
      it(`consumes a full-page ${outcome} result without losing the destination`, async () => {
        history.replaceState(
          { visit: 1 },
          '',
          '/console/tools?connect=calendar&result=' +
            outcome +
            '&keep=yes&keep=two#section'
        );
        const length = history.length;
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitUntil(() =>
          panel(el)?.textContent?.includes('Request expired')
        );
        const params = new URLSearchParams(location.search);
        expect(params.has('result')).to.be.false;
        expect(params.get('connect')).to.equal('calendar');
        expect(params.getAll('keep')).to.deep.equal(['yes', 'two']);
        expect(location.hash).to.equal('#section');
        expect(history.state).to.deep.equal({ visit: 1 });
        expect(history.length).to.equal(length);
      });
    }

    it('resumes saved personal setup before consuming its result', async () => {
      sessionStorage.setItem('preloop.tools.mcpSetup', 'personal:calendar');
      history.replaceState(
        {},
        '',
        '/console/tools?connect=calendar&result=failed'
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const params = new URLSearchParams(location.search);
      expect(params.get('setup_service')).to.equal('calendar');
      expect(params.get('connect')).to.equal('calendar');
      expect(params.has('result')).to.be.false;
      expect(sessionStorage.getItem('preloop.tools.mcpSetup')).to.be.null;
      expect(panel(el)).to.be.undefined;
    });

    it('leaves unrelated and ambiguous outcomes alone', async () => {
      for (const query of [
        'result=failed',
        'connect=calendar&result=unknown',
        'connect=calendar&result=connected&result=failed',
        'connect=calendar&result=failed&assign=other',
      ]) {
        history.replaceState({}, '', '/console/tools?' + query);
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await personalRow(el);
        expect(
          new URLSearchParams(location.search).getAll('result')
        ).to.deep.equal(new URLSearchParams(query).getAll('result'));
        el.remove();
      }
    });

    it('leaves the personal result visible to an opener', async () => {
      const opener = sinon.stub(window, 'opener').value({});
      try {
        history.replaceState(
          {},
          '',
          '/console/tools?connect=calendar&result=failed'
        );
        await fixture<ToolsView>(html`<tools-view></tools-view>`);
        expect(new URLSearchParams(location.search).get('result')).to.equal(
          'failed'
        );
      } finally {
        opener.restore();
      }
    });
  });

  it('updates the directory and Your connections when an open sign-in expires', async () => {
    const server = {
      id: 'calendar',
      name: 'Calendar',
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      member_connection_state: 'connecting',
      member_sign_in_error: null as string | null,
    };
    const servers = fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () => Response.json([server]));
    fetchStub.withArgs('/api/v1/upstream-connections').callsFake(async () =>
      Response.json([
        {
          server_id: server.id,
          name: server.name,
          auth_type: 'oauth',
          state: server.member_connection_state,
          sign_in_error: server.member_sign_in_error,
        },
      ])
    );
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const root = el.shadowRoot!;
      const summary = () =>
        root
          .querySelector('tools-editor-component')
          ?.shadowRoot?.querySelector('upstream-connections')?.shadowRoot;
      const panel = () =>
        root.querySelector('upstream-connections')?.shadowRoot;
      await waitForConnection(() => !!panel()?.querySelector('[data-server]'));
      expect(summary()?.textContent).to.contain('Sign-in in progress');
      expect(panel()?.textContent).to.contain('Sign-in in progress');
      server.member_connection_state = 'reconnect_required';
      server.member_sign_in_error = 'expired';
      await clock.tickAsync(30000);
      await waitForConnection(
        () => !!panel()?.textContent?.includes('Request expired')
      );
      for (const row of [summary(), panel()]) {
        expect(row?.textContent).to.contain('Request expired');
        expect(row?.textContent).to.contain('Retry');
      }
      const requests = servers.callCount;
      await clock.tickAsync(60000);
      expect(servers.callCount).to.equal(requests);
    } finally {
      clock.restore();
    }
  });

  it('keeps the active edit and recovers after a temporary status read failure', async () => {
    const row = {
      id: 'calendar',
      name: 'Calendar',
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      member_connection_state: 'connecting',
    };
    const servers = fetchStub.withArgs('/api/v1/mcp-servers');
    servers.onFirstCall().resolves(Response.json([row]));
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: true, assignments: [] })
      );
    servers.onSecondCall().resolves(new Response(null, { status: 503 }));
    servers.onThirdCall().resolves(
      Response.json([
        {
          ...row,
          member_connection_state: 'reconnect_required',
          member_sign_in_error: 'expired',
        },
      ])
    );
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await clock.tickAsync(100);
      (el as any).editingMCPServer = row;
      await el.updateComplete;
      const form = el.shadowRoot!.querySelector('mcp-server-form')!;
      (form as any).serverName = 'Unfinished edit';
      await clock.tickAsync(30100);
      expect((el as any).editingMCPServer).to.equal(row);
      await clock.tickAsync(30100);
      expect((el as any).editingMCPServer.member_sign_in_error).to.equal(
        'expired'
      );
      expect(el.shadowRoot!.querySelector('mcp-server-form')).to.equal(form);
      expect((form as any).serverName).to.equal('Unfinished edit');
    } finally {
      clock.restore();
    }
  });

  it('limits a personal return to the requested service without directory access', async () => {
    history.replaceState(
      {},
      '',
      '/console/tools?connect=calendar&result=failed'
    );
    fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'self',
        account_id: 'account',
        permissions: ['view_tools'],
      })
    );
    fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () => new Response(null, { status: 403 }));
    const path = '/api/v1/upstream-connections';
    fetchStub.withArgs(path + '?server_id=calendar').callsFake(async () =>
      Response.json([
        {
          server_id: 'calendar',
          name: 'Calendar',
          auth_type: 'oauth',
          state: 'reconnect_required',
          sign_in_error: 'expired',
          can_administer: false,
        },
      ])
    );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('upstream-connections')
        ?.shadowRoot?.textContent?.includes('Request expired')
    );
    expect(
      fetchStub
        .getCalls()
        .filter(({ args }) => String(args[0]).startsWith(path))
        .map(({ args }) => args[0])
    ).to.deep.equal([path + '?server_id=calendar']);
  });

  it('resumes a scoped personal setup failure only for the matching server', async () => {
    for (const id of ['other', 'calendar']) {
      sessionStorage.setItem('preloop.tools.mcpSetup', 'personal:calendar');
      history.replaceState(
        {},
        '',
        '/console/tools#server=' + id + '&setup_mcp=error&stage=registration'
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      expect(
        new URLSearchParams(location.search).get('setup_service')
      ).to.equal(id === 'calendar' ? id : null);
      expect(sessionStorage.getItem('preloop.tools.mcpSetup')).to.be.null;
      el.remove();
    }
  });

  it('prioritizes a personal return over a remembered tab', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    history.replaceState(
      {},
      '',
      '/console/tools?connect=calendar&result=failed'
    );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    expect((el as any).activeTab).to.equal('mcp');
    localStorage.removeItem('preloop.tools.tab');
  });

  for (const result of [
    'null',
    'removed',
    'replaced',
    'refused',
    'signed out',
  ]) {
    it(`drops an obsolete sign-in after the refresh is ${result}`, async () => {
      const row = {
        id: 'calendar',
        name: 'Calendar',
        auth_type: 'oauth',
        connection_mode: 'per_member',
        status: 'active',
        member_connection_state: 'connecting',
      };
      const servers = fetchStub.withArgs('/api/v1/mcp-servers');
      servers.onFirstCall().resolves(Response.json([row]));
      servers
        .onSecondCall()
        .resolves(
          result === 'refused'
            ? new Response(null, { status: 403 })
            : Response.json(
                result === 'removed'
                  ? []
                  : result === 'replaced'
                    ? [{ ...row, grant_revision: 'replacement' }]
                    : [{ ...row, member_connection_state: null }]
              )
        );
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitForConnection(() => !!el['mcpServers'].length);
        expect(el['mcpServers'][0].member_connection_state).to.equal(
          'connecting'
        );
        if (result === 'signed out') {
          localStorage.removeItem('accessToken');
          window.dispatchEvent(new Event('auth-change'));
        }
        await clock.tickAsync(30000);
        await waitForConnection(
          () => el['mcpServers'][0]?.member_connection_state == null
        );
        expect(el['mcpServers'][0]?.member_connection_state ?? null).to.be.null;
        await clock.tickAsync(60000);
        expect(servers.callCount).to.equal(result === 'signed out' ? 1 : 2);
      } finally {
        clock.restore();
      }
    });
  }

  it('only invalidates represented grants and replaces an equal-state reason', async () => {
    const row = {
      name: 'Calendar',
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      member_connection_state: 'reconnect_required',
      member_sign_in_error: 'expired',
    };
    fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () =>
        Response.json(['one', 'two'].map((id) => ({ ...row, id })))
      );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => (el as any).mcpServers.length === 2);
    const second = (el as any).mcpServers[1];
    (el as any).editingMCPServer = (el as any).mcpServers[0];
    const update = (state: string | null) =>
      el.shadowRoot!.querySelector('.main-column')!.dispatchEvent(
        new CustomEvent('member-connections-changed', {
          detail: [{ server_id: 'one', state, sign_in_error: 'invalid_scope' }],
        })
      );
    update('reconnect_required');
    expect((el as any).editingMCPServer.member_sign_in_error).to.equal(
      'invalid_scope'
    );
    update(null);
    expect((el as any).mcpServers[0].member_sign_in_error).to.be.null;
    expect((el as any).editingMCPServer.member_connection_state).to.be.null;
    expect((el as any).mcpServers[1]).to.equal(second);
  });

  for (const result of ['changed scope', 'unknown outcome']) {
    it(`ignores the saved personal target on ${result}`, async () => {
      sessionStorage.setItem('preloop.tools.mcpSetup', 'personal:calendar');
      if (result === 'changed scope')
        sessionStorage.setItem('preloop.tools.mcpSetup.scope', 'other');
      const outcome = result === 'changed scope' ? 'failed' : 'unknown';
      history.replaceState(
        {},
        '',
        '/console/tools?connect=calendar&result=' + outcome
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      expect(el.shadowRoot!.querySelector('mcp-connection-setup')).to.be.null;
      expect(sessionStorage.getItem('preloop.tools.mcpSetup')).to.be.null;
    });
  }

  it('keeps the directory and Your connections in sync after token changes', async () => {
    const server = {
      id: 'calendar',
      name: 'Calendar',
      auth_type: 'bearer',
      status: 'active',
      connection_mode: 'per_member',
      member_connection_state: 'disconnected',
    };
    const path = '/api/v1/upstream-connections';
    fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () => Response.json([server]));
    fetchStub
      .withArgs(
        sinon.match(
          /^\/api\/v1\/upstream-connections(?:\?server_id=calendar)?$/
        )
      )
      .callsFake(async () =>
        Response.json([
          {
            server_id: server.id,
            auth_type: server.auth_type,
            name: server.name,
            state: server.member_connection_state,
            can_administer: false,
          },
        ])
      );
    fetchStub.withArgs(path + '/calendar/token').callsFake(async () => {
      server.member_connection_state = 'connected';
      return new Response(null, { status: 204 });
    });
    fetchStub.withArgs(path + '/calendar').callsFake(async () => {
      server.member_connection_state = 'disconnected';
      return new Response(null, { status: 204 });
    });
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const root = el.shadowRoot!;
    const summary = () =>
      root
        .querySelector('tools-editor-component')
        ?.shadowRoot?.querySelector('upstream-connections')?.shadowRoot;
    await waitUntil(() => !!summary()?.querySelector('sl-button'));
    const panel = root.querySelector('upstream-connections')!.shadowRoot!;
    expect(panel.textContent).to.contain('Not connected');
    summary()!.querySelector('sl-button')!.click();
    await waitUntil(() => !!summary()!.querySelector('input'));
    summary()!.querySelector('input')!.value = 'synthetic';
    summary()!.querySelector('form')!.requestSubmit();
    await waitUntil(() => panel.textContent!.includes('Disconnect'));
    expect(summary()!.textContent).to.contain('Connected');
    [...panel.querySelectorAll('sl-button')]
      .find((item) => item.textContent?.trim() === 'Disconnect')!
      .click();
    await waitUntil(() => summary()!.textContent!.includes('Not connected'));
    expect(panel.textContent).to.contain('Not connected');
  });

  it('shows assigned tools and hides unavailable actions for a viewer', async () => {
    const reply = (path: RegExp, data: unknown) =>
      fetchStub
        .withArgs(sinon.match(path))
        .callsFake(async () => Response.json(data));
    reply(/users\/me$/, {
      id: 'viewer',
      permissions: ['view_tools', 'view_mcp_servers', 'view_approvals'],
    });
    reply(/tool-sets\/mine$/, {
      can_manage: false,
      assignments: [
        {
          name: 'Investigation',
          slug: 'investigate',
          source: 'team',
          label: 'Support',
          enabled: true,
        },
      ],
    });
    reply(/mcp-servers$/, [
      {
        name: 'Desk',
        id: 'desk',
        auth_type: 'oauth',
        connection_state: 'connected',
      },
    ]);
    reply(
      /tools\/summary$/,
      ['lookup', 'write'].map((name) => ({
        name,
        upstream_name: name,
        source: 'mcp',
        source_id: 'desk',
        source_name: 'Desk',
        is_supported: true,
        is_enabled: true,
        in_tool_sets: name === 'lookup',
      }))
    );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        root.querySelector('tools-editor-component') &&
        !(el as any).toolsContextLoading
    );
    const editor = root.querySelector('tools-editor-component') as any;
    expect(editor.tools.map((t: ToolWithRules) => t.name)).to.deep.equal([
      'lookup',
    ]);
    expect(editor.shadowRoot.querySelector('sl-menu-item')).to.be.null;
    expect(root.textContent).to.include('Investigation');
    expect(root.textContent).to.include('Support');
    expect(root.querySelector('mcp-setup-dialog')).to.have.property(
      'inheritedSlug',
      'investigate'
    );
    expect(root.querySelector('tool-sets-panel')).to.be.null;
    (root.querySelector('[data-catalogue]') as HTMLElement).click();
    await el.updateComplete;
    expect(editor.tools.length).to.equal(2);
    (el as any).activeTab = 'workflows';
    await el.updateComplete;
    expect(
      root.querySelector(
        '[data-workflow-new],[data-workflow-delete],[data-workflow-edit]'
      )
    ).to.be.null;
    expect(root.textContent).to.include('Security');
  });

  for (const [path, modern, manager, panel] of [
    ['tools', false, true, true],
    ['tools', true, true, false],
    ['tools/tool-sets', true, true, true],
    ['tools/tool-sets', true, false, false],
    ['agents/connections', true, false, false],
  ] as const) {
    it(`keeps assignments and gates tool set management on ${path} (new frame ${modern}, manager ${manager})`, async () => {
      const previous = location.href;
      history.replaceState({}, '', '/console/' + path);
      setNewConsoleForTest(modern);
      fetchStub
        .withArgs(sinon.match(/users\/me$/))
        .callsFake(async () =>
          Response.json({ id: 'member', permissions: ['view_tools'] })
        );
      fetchStub.withArgs(sinon.match(/tool-sets\/mine$/)).callsFake(async () =>
        Response.json({
          can_manage: manager,
          assignments: [{ name: 'Reports', slug: 'reports', enabled: true }],
        })
      );
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitUntil(() => !el['toolsContextLoading']);
        await el.updateComplete;
        const root = el.shadowRoot!;
        expect(
          root.querySelector('[aria-label="Your tool sets"]')?.textContent
        ).to.include('Reports');
        expect(!!root.querySelector('tool-sets-panel')).to.equal(panel);
        if (path === 'agents/connections') {
          const actions = root.querySelector('[data-connections-actions]')!;
          expect(actions.querySelector('[value="setup"]')).to.exist;
          expect(
            actions.querySelectorAll(
              '[value="add"],[value="import"],[value="export"]'
            ).length
          ).to.equal(0);
        }
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });
  }

  it('loads client activity and tool set bindings when the clients tab opens', async () => {
    const origin = location.href;
    fetchStub
      .withArgs(sinon.match(/tool-sets\/mine$/))
      .callsFake(async () =>
        Response.json({ can_manage: true, assignments: [] })
      );
    try {
      fetchStub.withArgs(sinon.match(/connected-mcp-clients$/)).callsFake(
        async () =>
          new Response(
            JSON.stringify([
              {
                client_name: 'Sample client',
                user_name: 'Test member',
                client_id: 'sample client',
                scoped_rules: [
                  {
                    id: 'one',
                    tool: 'search',
                    action: 'deny',
                    condition: 'true',
                    enabled: true,
                  },
                ],
                user_id: 'member',
                tool_calls: 3,
                tool_set_id: 'set-1',
                inherited_tool_sets: [
                  { source: 'team', label: 'Support', name: 'Investigation' },
                ],
              },
            ])
          )
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() =>
        el.shadowRoot!.querySelector('sl-tab[panel="clients"]')
      );
      (
        el.shadowRoot!.querySelector('sl-tab[panel="clients"]') as HTMLElement
      ).click();
      await waitUntil(() =>
        el
          .shadowRoot!.querySelector('connected-mcp-clients')
          ?.shadowRoot?.querySelector('tbody tr')
      );
      const panel = el.shadowRoot!.querySelector(
        'connected-mcp-clients'
      )!.shadowRoot!;
      expect(location.search).to.include('tab=clients');
      expect(
        panel.querySelector('summary')?.textContent?.replace(/\s+/g, ' ')
      ).to.contain('1 scoped rule');
      expect(
        panel.querySelector('details')?.textContent?.replace(/\s+/g, ' ')
      ).to.contain('Deny · search');
      expect(el.shadowRoot!.querySelector('sl-tab[panel="sets"]')).to.be.null;
      expect(el.shadowRoot!.querySelectorAll('tool-sets-panel')).to.have.length(
        1
      );
      expect(panel.querySelector('tbody tr')!.textContent).to.include(
        'Sample client'
      );
      expect(panel.querySelector('tool-set-binding')).to.have.property(
        'value',
        'set-1'
      );
      expect(panel.querySelector('tool-set-binding')).to.have.property(
        'path',
        '/clients/member/sample%20client'
      );
      expect(panel.textContent).to.include('Investigation');
      expect(panel.textContent).to.include('Support');
      expect(panel.querySelector('.count')!.textContent).to.equal('3');
    } finally {
      history.replaceState(null, '', origin);
    }
  });

  for (const [stage, message] of [
    [
      'token_exchange',
      'Preloop could not exchange the provider’s sign-in code. Reconnect the account.',
    ],
    [
      'authorization',
      'Sign-in ended before the provider granted access. Start sign-in again.',
    ],
    [
      'saving',
      'The connection changed in Preloop during sign-in. Start again.',
    ],
    ['unrecognized', 'Start sign-in again from the server.'],
  ]) {
    it(`shows the OAuth callback failure for ${stage} and consumes the hash`, async () => {
      window.history.replaceState({}, '', `#setup_mcp=error&stage=${stage}`);
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const alert = el.shadowRoot!.querySelector('sl-alert[variant="danger"]');
      expect(alert?.textContent).to.contain(message);
      expect(window.location.hash).to.equal('');
    });
  }

  for (const [reason, text] of [
    ['dns', 'could not resolve the server hostname'],
    ['token_endpoint', 'missing token_endpoint'],
    ['issuer_path', '/{path}/.well-known/openid-configuration'],
    ['no_metadata', '/.well-known/oauth-protected-resource'],
    ['untrusted', 'could not read the provider'],
  ]) {
    it(`explains discovery failure ${reason} using only fixed messages`, async () => {
      history.replaceState(
        {},
        '',
        `#setup_mcp=error&stage=discovery&reason=${reason}`
      );
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const alert = el.shadowRoot!.querySelector('sl-alert[variant="danger"]');
      expect(alert?.textContent).to.contain(text);
      expect(alert?.textContent).not.to.contain('untrusted');
      expect(location.hash).to.equal('');
    });
  }

  it('keeps the notice of saved suggested rules until dismissed', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const created = (el as any)._reportSavedRules([
      {
        tool: 'create_refund',
        action: 'require_approval',
        status: 'created',
        summary: 'Sentence for refunds.',
      },
      {
        tool: 'list_invoices',
        action: 'allow',
        status: 'exists',
        summary: 'Sentence for reads.',
      },
    ]);
    await el.updateComplete;
    expect(created).to.equal(true);
    const notice = el.shadowRoot!.querySelector(
      '[data-testid="starter-notice"]'
    )!;
    expect(notice.textContent).to.contain('1 rule added');
    expect(notice.textContent).to.contain('Sentence for refunds.');
    expect(notice.textContent).not.to.contain('Sentence for reads.');

    notice.dispatchEvent(new CustomEvent('sl-after-hide'));
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="starter-notice"]')
    ).to.equal(null);
  });

  it('counts a large save once and opens the rules for the saved server', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const results = Array.from({ length: 143 }, (_, i) => ({
      tool: `update_${i}`,
      action: 'require_approval',
      status: 'created',
      summary: `Review update_${i}`,
    }));
    (el as any)._reportSavedRules(results, { id: 'server-1', name: 'Records' });
    await el.updateComplete;
    const notice = el.shadowRoot!.querySelector(
      '[data-testid="starter-notice"]'
    )!;
    expect(notice.textContent).to.contain('143 rules added');
    expect(notice.textContent).to.contain('Records');
    expect(notice.textContent).not.to.contain('Review update_');
    expect(notice.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/policies?server=server-1'
    );

    const changed = (el as any)._reportSavedRules(
      [{ ...results[0], status: 'exists' }],
      { id: 'server-1', name: 'Records' }
    );
    await el.updateComplete;
    expect(changed).to.equal(false);
    expect(notice.textContent).to.contain('1 rule already exists');
    expect(notice.textContent).not.to.contain('143');
  });

  for (const [path, panel] of [
    ['agents/connections', 'clients'],
    ['tools/native', 'native'],
    ['inbox/approval-routes?edit_workflow=policy-2', 'workflows'],
    ['tools?server=s%2F1', 'mcp'],
  ] as const) {
    it(`places the existing ${panel} panel at ${path}`, async () => {
      const previous = location.href;
      history.replaceState({}, '', '/console/' + path + '#row');
      setNewConsoleForTest(true);
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitUntil(() => !el['loading']);
        expect(el['activeTab']).to.equal(panel);
        if (panel === 'workflows') {
          expect(el['showPolicyDialog']).to.equal(true);
          expect(el['editingPolicy']?.id).to.equal('policy-2');
        }
        if (panel === 'mcp') expect(el['detailId']).to.equal('s/1');
        expect(location.hash).to.equal('#row');
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });
  }

  it('gives Native tools the Servers and Tool sets header, one primary and More', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools/native');
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !el['loading']);
      el['currentUser'] = {
        ...(el['currentUser'] ?? {}),
        permissions: ['manage_policies', 'manage_tools', 'view_tools'],
      } as any;
      await el.updateComplete;
      const root = el.shadowRoot!;
      // The old Tools header, its sentence and its counted tabs are gone.
      const old = root.querySelector('view-header') as HTMLElement;
      expect(getComputedStyle(old).display).to.equal('none');
      const head = root.querySelector('tools-page-header')!;
      await (head as any).updateComplete;
      const shadow = head.shadowRoot!;
      expect(shadow.querySelector('h1')!.textContent).to.equal('Native tools');
      expect(document.title).to.equal(pageTitle('Native tools'));
      expect(shadow.querySelector('.page-state')!.textContent).to.equal(
        'See which native calls ask for approval.'
      );
      expect(
        [...shadow.querySelectorAll('nav a')].map((a) => [
          a.textContent,
          a.getAttribute('aria-current'),
        ])
      ).to.deep.equal([
        ['Servers', 'false'],
        ['Tool sets', 'false'],
        ['Native tools', 'page'],
      ]);
      const primaries = head.querySelectorAll('sl-button[variant="primary"]');
      expect([...primaries].map((b) => b.textContent!.trim())).to.deep.equal([
        'Change default',
      ]);
      expect(
        [...head.querySelectorAll('sl-menu-item')].map((i) =>
          i.textContent!.trim()
        )
      ).to.deep.equal([
        'Connect an agent',
        'Connection setup',
        'Import configuration',
        'Export configuration',
      ]);
      expect(root.querySelector('sl-tab-group') === null).to.equal(true);
      expect(root.querySelector('.tab-intro') !== null).to.equal(true);
      // No empty status band between the tabs and the list.
      expect(
        root.querySelector(
          'div[role=status][aria-live=polite][aria-atomic]'
        ) === null
      ).to.equal(true);
      await waitUntil(() =>
        root.querySelector('#native-approvals-default-switch')
      );
      (primaries[0] as HTMLElement).click();
      await waitUntil(
        () =>
          root.activeElement ===
          root.querySelector('#native-approvals-default-switch')
      );
    } finally {
      resetConsolePreferencesForTest();
      history.replaceState({}, '', previous);
    }
    // The old frame keeps its header and counted tabs.
    history.replaceState({}, '', '/console/tools/native');
    const classic = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !classic['loading']);
    expect(
      classic.shadowRoot!.querySelector('tools-page-header') === null
    ).to.equal(true);
    expect(classic.shadowRoot!.querySelector('sl-tab-group') !== null).to.equal(
      true
    );
    history.replaceState({}, '', previous);
  });

  it('keeps counts off the page tabs and points to the moved tabs', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools');
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !el['loading']);
      await el.updateComplete;
      const header = el.shadowRoot!.querySelector('view-header') as any;
      // Tab labels carry no counts that could disagree with the Servers page.
      expect(header.tabCounts).to.deep.equal({});
      const hrefs = [
        ...el.shadowRoot!.querySelectorAll('.moved-pointers a'),
      ].map((a) => a.getAttribute('href'));
      expect(hrefs).to.deep.equal([
        '/console/agents/connections',
        '/console/inbox/approval-routes',
      ]);
    } finally {
      resetConsolePreferencesForTest();
      history.replaceState({}, '', previous);
    }
    const old = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !old['loading']);
    const oldHeader = old.shadowRoot!.querySelector('view-header') as any;
    expect(oldHeader.tabCounts).to.deep.equal({});
    expect(old.shadowRoot!.querySelector('.moved-pointers')).to.equal(null);
  });

  it('gives Connections its own sentence, one primary and the rest under More', async () => {
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: false, assignments: [] })
      );
    const previous = location.href;
    history.replaceState({}, '', '/console/agents/connections');
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !el['loading']);
      await el.updateComplete;
      const root = el.shadowRoot!;
      const text = root.querySelector('.moved-pointers')!.textContent!;
      expect(text).to.contain('See how apps reach the gateway');
      expect(text).not.to.contain('Tools your agents can call');
      const actions = root.querySelector('[data-connections-actions]')!;
      const primaries = [
        ...root.querySelectorAll('sl-button[variant="primary"]'),
      ].filter((button) => !button.closest('[hidden]'));
      expect(primaries.map((b) => b.textContent!.trim())).to.deep.equal([
        'Connect an agent',
      ]);
      const items = [...actions.querySelectorAll('sl-menu-item')].map((item) =>
        item.textContent!.trim()
      );
      expect(items).to.include.members([
        'Set up MCP',
        'Import configuration',
        'Export configuration',
      ]);
      // Today's server toolbar stays in the DOM, hidden, for Tools.
      expect(
        root.querySelector('[data-mcp-setup]')!.closest('[hidden]')
      ).to.not.equal(null);
      (primaries[0] as HTMLElement).click();
      expect(el['showSetupDialog']).to.equal(true);
      el['showSetupDialog'] = false;
      const menu = actions.querySelector('sl-menu')!;
      const opened = sinon.stub(el as any, '_openMcpSetup').resolves();
      menu.dispatchEvent(
        new CustomEvent('sl-select', {
          detail: { item: { value: 'setup' } },
        })
      );
      expect(opened.calledOnce).to.equal(true);
      opened.restore();
    } finally {
      resetConsolePreferencesForTest();
      history.replaceState({}, '', previous);
    }
    // Switch off: the clients tab keeps today's header and toolbar.
    history.replaceState({}, '', '/console/tools?tab=clients');
    try {
      const old = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !old['loading']);
      const root = old.shadowRoot!;
      expect(root.querySelector('[data-connections-actions]')).to.equal(null);
      expect(
        root.querySelector('[data-mcp-setup]')!.closest('[hidden]')
      ).to.equal(null);
      const header = root.querySelector('view-header') as any;
      expect(header.description).to.contain('Tools your agents can call');
    } finally {
      history.replaceState({}, '', previous);
    }
  });

  it('opens Tools, not a remembered Connections tab, once the new frame is decided', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools');
    localStorage.setItem('preloop.tools.tab', 'clients');
    resetConsolePreferencesForTest();
    try {
      // A full load: the view connects before the frame is known.
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !el['loading']);
      expect(el['activeTab']).to.equal('clients');
      setNewConsoleForTest(true);
      await el.updateComplete;
      expect(el['activeTab']).to.equal('mcp');
      expect(location.pathname).to.equal('/console/tools');
      expect(new URLSearchParams(location.search).get('tab')).to.not.equal(
        'clients'
      );
      const header = el.shadowRoot!.querySelector('view-header') as any;
      expect(header.headerText).to.equal('Tools');
    } finally {
      localStorage.removeItem('preloop.tools.tab');
      resetConsolePreferencesForTest();
      history.replaceState({}, '', previous);
    }
  });

  it('preserves a tab explicitly selected after restoring the old Tools tab', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?scope=all#section');
    localStorage.setItem('preloop.tools.tab', 'clients');
    resetConsolePreferencesForTest();
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !el['loading']);
      el['_handleTabShow'](
        new CustomEvent('sl-tab-show', { detail: { name: 'native' } })
      );
      setNewConsoleForTest(true);
      await el.updateComplete;
      expect(el['activeTab']).to.equal('native');
      expect(location.search).to.equal('?scope=all&tab=native');
      expect(location.hash).to.equal('#section');
    } finally {
      localStorage.removeItem('preloop.tools.tab');
      resetConsolePreferencesForTest();
      history.replaceState({}, '', previous);
    }
  });

  it('opens the route editor from an approval readiness fix link', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?tab=mcp&edit_workflow=new');
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => (el as any).showPolicyDialog === true);
      expect((el as any).editingPolicy).to.equal(null);
      expect(new URL(location.href).searchParams.has('edit_workflow')).to.equal(
        false
      );
    } finally {
      history.replaceState({}, '', previous);
    }
  });

  it('opens the Add MCP server dialog from the Connect a tool step', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?add_server=1');
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => (el as any).isAddingMCPServer === true);
      expect(new URL(location.href).searchParams.has('add_server')).to.equal(
        false
      );
    } finally {
      history.replaceState({}, '', previous);
    }
  });

  it('reserves the summary and rows without replacing the tabs on first load', async () => {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    fetchStub.withArgs('/api/v1/tools/summary').returns(pending);
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const root = el.shadowRoot!;
    const tabs = root.querySelector('sl-tab-group');
    try {
      expect(root.querySelector('.tools-placeholder .summary-placeholder')).to
        .exist;
      expect(
        root.querySelectorAll('.tools-placeholder sl-skeleton')
      ).to.have.length(9);
      expect(root.querySelector('.tool-count')?.textContent).to.equal('…');
    } finally {
      release(
        new Response('[]', { headers: { 'Content-Type': 'application/json' } })
      );
    }
    await waitUntil(() => !(el as any).loading);
    expect(root.querySelector('sl-tab-group')).to.equal(tabs);
    expect(root.querySelector('.tools-placeholder')).to.equal(null);
  });

  it('opens a workflow link when the router reuses the mounted tools view', async () => {
    history.replaceState({}, '', '/console/tools?tab=mcp');
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).toolsContextLoading);
    expect((el as any).showPolicyDialog).to.equal(false);
    // Same-path routing updates location and calls onAfterEnter, without popstate.
    history.pushState({}, '', '/console/tools?tab=mcp&edit_workflow=new');
    el.onAfterEnter();
    await el.updateComplete;
    expect((el as any).showPolicyDialog).to.equal(true);
    expect(location.search).not.to.contain('edit_workflow');
  });

  it('refreshes unhealthy server state and shows a failed scan diagnostic', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).loading);
    const diagnostic = 'Scan failed. Cached tools were retained. HTTP 401.';
    fetchStub
      .withArgs('/api/v1/mcp-servers/example-server/scan')
      .resolves(
        new Response(JSON.stringify({ detail: diagnostic }), { status: 502 })
      );
    const reload = sinon.spy(el as any, 'loadData');
    await (el as any)._handleScanMCPServer('example-server');
    expect(reload.calledOnce).to.equal(true);
    expect((el as any).error).to.equal(diagnostic);
    reload.restore();
  });

  it('opens the same saved connection at its key field after a provider rejects registration', async () => {
    const id = '00000000-0000-4000-8000-000000000001';
    window.history.replaceState(
      {},
      '',
      `#server=${id}&api_key=1&setup_mcp=error&stage=callback_rejected`
    );
    fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () =>
      Response.json([
        {
          id,
          name: 'Example',
          status: 'error',
          auth_type: 'oauth',
          connection_mode: 'shared',
        },
      ])
    );
    fetchStub.withArgs(`/api/v1/mcp-servers/${id}`).resolves(
      new Response(
        JSON.stringify({
          id,
          name: 'Example',
          url: 'https://example.com/mcp',
          auth_type: 'oauth',
        })
      )
    );
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const alert = el.shadowRoot!.querySelector('sl-alert[variant="danger"]')!;
    expect(alert.textContent).to.contain(
      'The provider rejected the callback address'
    );
    await waitUntil(
      () => !!alert.querySelector('sl-button[variant="primary"]')
    );
    (
      alert.querySelector('sl-button[variant="primary"]') as HTMLElement
    ).click();
    await waitUntil(() => el.shadowRoot!.querySelector('mcp-server-form'));
    const form = el.shadowRoot!.querySelector('mcp-server-form') as any;
    expect(form.server.id).to.equal(id);
    expect(alert.textContent).to.contain('Change server to an API key');
    expect(form.shadowRoot.textContent).to.contain(
      'changes how everyone connects'
    );
    expect(form.shadowRoot.querySelector('[name="bearer_token"]')).to.exist;
    expect(form.shadowRoot.querySelector('[name="auth_type"]').value).to.equal(
      'bearer'
    );
    const scan = sinon.stub(el as any, '_handleScanMCPServer').resolves();
    form.dispatchEvent(
      new CustomEvent('server-updated', {
        detail: { server: { ...form.server, auth_type: 'bearer' } },
      })
    );
    expect(scan.calledOnceWithExactly(id)).to.be.true;
    expect((el as any).oauthAlert).to.equal(null);
  });

  for (const modern of [false, true]) {
    it(`rechecks own-server authority on edit in the Tools host (new frame: ${modern})`, async () => {
      setNewConsoleForTest(modern);
      const server = {
        id: 'server',
        name: 'Reports',
        url: 'https://example.com/mcp',
        status: 'active',
        auth_type: 'oauth',
        connection_mode: 'shared',
        owner_user_id: 'viewer',
      };
      fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
        Response.json({
          id: 'viewer',
          account_id: 'account',
          permissions: [
            'view_tools',
            'view_mcp_servers',
            'manage_own_mcp_servers',
          ],
        })
      );
      fetchStub
        .withArgs('/api/v1/mcp-servers')
        .callsFake(async () => Response.json([server]));
      let owner: string | null = null;
      fetchStub
        .withArgs('/api/v1/mcp-servers/server')
        .callsFake(async () =>
          Response.json({ ...server, owner_user_id: owner })
        );
      try {
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        const root = el.shadowRoot!;
        const editor = () =>
          root.querySelector('tools-editor-component')?.shadowRoot;
        const edit = () =>
          editor()?.querySelector<HTMLElement>('[data-action="edit"]');
        await waitUntil(() => !!edit());
        edit()!.click();
        await waitUntil(() =>
          fetchStub.calledWith('/api/v1/mcp-servers/server')
        );
        await el.updateComplete;
        expect(root.querySelector('mcp-server-form')).to.be.null;
        owner = 'viewer';
        edit()!.click();
        await waitUntil(() => !!root.querySelector('mcp-server-form'));
        expect(root.querySelector('mcp-server-form')).to.have.property(
          'canManageDiscovery',
          false
        );
        expect(
          editor()!.querySelector(
            '[data-action="add-rule"], .server-access-action'
          )
        ).to.be.null;
        expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'PUT')).to
          .be.false;
      } finally {
        resetConsolePreferencesForTest();
      }
    });
  }

  it('fetches OAuth edit details on demand and preserves credential markers', async () => {
    const detail = {
      id: 'oauth-server',
      name: 'OAuth',
      auth_type: 'oauth',
      url: 'https://example.com/mcp',
      transport: 'http-streaming',
      auth_config: {
        client_id: 'public-client',
        client_secret: '***REDACTED***',
      },
    };
    fetchStub
      .withArgs('/api/v1/mcp-servers/oauth-server')
      .resolves(new Response(JSON.stringify(detail), { status: 200 }));
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    expect(fetchStub.calledWith('/api/v1/mcp-servers/oauth-server')).to.equal(
      false
    );
    await waitUntil(() => !!el['currentUser']?.id);
    await (el as any)._handleServerEdit(
      new CustomEvent('edit-server', {
        detail: { ...detail, auth_config: { client_id: 'public-client' } },
      })
    );
    await el.updateComplete;
    const form = el.shadowRoot!.querySelector('mcp-server-form') as any;
    expect(form.server.auth_config).to.deep.equal(detail.auth_config);
  });

  it('does not open an incomplete OAuth edit form when detail loading fails', async () => {
    fetchStub
      .withArgs('/api/v1/mcp-servers/oauth-server')
      .resolves(new Response('{}', { status: 500 }));
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !!el['currentUser']?.id);
    await (el as any)._handleServerEdit(
      new CustomEvent('edit-server', {
        detail: { id: 'oauth-server' },
      })
    );
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('mcp-server-form')).to.equal(null);
    expect((el as any).error).to.equal(
      'Failed to load MCP server for editing.'
    );
  });

  it('renders summary rows while catalogs are pending and loads schemas only on expansion', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url === '/api/v1/mcp-servers') await pending;
      let data: unknown = [];
      if (url.includes('/tools'))
        data = [
          {
            name: 'example_tool',
            description: 'Example',
            source: 'builtin',
            source_id: null,
            source_name: 'Built-in',
            is_enabled: true,
            is_supported: true,
            access_rules: [],
            schema: { properties: { name: { type: 'string' } } },
          },
        ];
      else if (url === '/api/v1/features') data = { features: {} };
      else if (url === '/api/v1/auth/users/me') data = { id: 'user-1' };
      return new Response(JSON.stringify(data), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    try {
      await waitUntil(
        () => !(el as any).loading && (el as any).tools.length === 1
      );
      await el.updateComplete;
      const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
      expect(editor).to.exist;
      expect(editor.hasAttribute('inert')).to.equal(true);
      expect(
        fetchStub
          .getCalls()
          .filter((call) => call.args[0].toString() === '/api/v1/tools')
      ).to.have.length(0);
    } finally {
      release();
    }
    await waitUntil(() => !(el as any).toolsContextLoading);
    const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
    editor.dispatchEvent(
      new CustomEvent('toggle-expand', { bubbles: true, composed: true })
    );
    await waitUntil(() => (el as any).toolsSchemasReady);
    expect((el as any).tools[0].schema.properties.name.type).to.equal('string');
    editor.dispatchEvent(
      new CustomEvent('toggle-expand', { bubbles: true, composed: true })
    );
    expect(
      fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString() === '/api/v1/tools')
    ).to.have.length(1);
  });

  it('asks tools/stats for per-tool totals only on first view (#1695)', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/api/v1/tools/stats')),
      'tools/stats was not requested'
    );
    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    const stats = urls.find((url) => url.includes('/api/v1/tools/stats'))!;
    expect(stats).to.contain('include_agents=false');
    // Input schemas stay on the full catalogue until a tool is expanded.
    expect(urls.some((url) => url.endsWith('/api/v1/tools'))).to.equal(false);
    el.remove();
  });

  it('asks only for the default models on first view (#1695)', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/api/v1/ai-models')),
      'ai-models was not requested'
    );
    const models = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/api/v1/ai-models'));
    // The page reads "is there a default model"; the full catalog was 75 KB
    // of a 206 KB first load on prod.
    expect(models).to.deep.equal(['/api/v1/ai-models?default_only=true']);
    el.remove();
  });

  it('hydrates same-name native and builtin tools from their own source', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).toolsContextLoading);
    const base = (el as any).tools[0];
    (el as any).tools = [
      { ...base, name: 'same_tool', source: 'builtin', source_id: null },
      { ...base, name: 'same_tool', source: 'native', source_id: null },
    ];
    fetchStub.withArgs('/api/v1/tools').resolves(
      new Response(
        JSON.stringify([
          {
            ...base,
            name: 'same_tool',
            source: 'native',
            source_id: null,
            schema: { properties: { native_arg: { type: 'number' } } },
          },
          {
            ...base,
            name: 'same_tool',
            source: 'builtin',
            source_id: null,
            schema: { properties: { builtin_arg: { type: 'string' } } },
          },
        ]),
        { headers: { 'Content-Type': 'application/json' } }
      )
    );
    await (el as any).loadToolSchemas();
    expect((el as any).tools[0].schema.properties).to.deep.equal({
      builtin_arg: { type: 'string' },
    });
    expect((el as any).tools[1].schema.properties).to.deep.equal({
      native_arg: { type: 'number' },
    });
  });

  it('keeps a new schema request active when a prior refresh response finishes', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).toolsContextLoading);
    const base = (el as any).tools[0];
    let releaseOld!: (response: Response) => void;
    let releaseNew!: (response: Response) => void;
    const oldResponse = new Promise<Response>((resolve) => {
      releaseOld = resolve;
    });
    const newResponse = new Promise<Response>((resolve) => {
      releaseNew = resolve;
    });
    const schemas = fetchStub.withArgs('/api/v1/tools');
    schemas.onFirstCall().returns(oldResponse);
    schemas.onSecondCall().returns(newResponse);
    const response = (field: string) =>
      new Response(
        JSON.stringify([
          { ...base, schema: { properties: { [field]: { type: 'string' } } } },
        ]),
        { headers: { 'Content-Type': 'application/json' } }
      );
    const oldLoad = (el as any).loadToolSchemas();
    await (el as any).loadData();
    expect((el as any).toolsSchemasLoading).to.equal(false);
    // Give the new generation its own transport wave rather than the API
    // client's shared GET promise, so stale view cleanup runs while it waits.
    invalidateApiCaches('refresh');
    const newLoad = (el as any).loadToolSchemas();
    const activeRequest = (el as any).toolsSchemaRequest;
    try {
      releaseOld(response('stale'));
      await oldLoad;
      expect((el as any).toolsSchemasLoading).to.equal(true);
      expect((el as any).toolsSchemaRequest).to.equal(activeRequest);
      expect((el as any).tools[0].schema).to.deep.equal({});
    } finally {
      releaseOld(response('stale'));
      releaseNew(response('current'));
      await newLoad;
    }
    expect((el as any).toolsSchemasLoading).to.equal(false);
    expect((el as any).toolsSchemasReady).to.equal(true);
    expect((el as any).tools[0].schema.properties).to.deep.equal({
      current: { type: 'string' },
    });
    expect(schemas.callCount).to.equal(2);
  });

  it('renders the summary strip counts and the unavailable count', async () => {
    const availableTool = {
      name: 'example_tool',
      description: 'Example tool',
      source: 'builtin',
      source_id: null,
      source_name: 'Built-in',
      schema: {},
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      schema_tokens_estimate: 1200,
    };
    const unavailableTool = {
      ...availableTool,
      name: 'tracker_tool',
      description: 'Needs a tracker',
      is_supported: false,
      unsupported_reason: 'Requires a connected tracker',
      schema_tokens_estimate: 800,
    };
    const agentTool = {
      name: 'Bash',
      description: 'Run a shell command',
      source: 'agent',
      source_id: null,
      source_name: 'Agent',
      adapters: ['Claude Code'],
      parameters: {
        command: { type: 'string', description: 'Shell command' },
      },
      schema: {
        type: 'object',
        properties: {
          command: { type: 'string', description: 'Shell command' },
        },
      },
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      access_rules: [],
      schema_tokens_estimate: 400,
    };

    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url.endsWith('/api/v1/tools') ||
        url.endsWith('/api/v1/tools/summary')
      ) {
        return new Response(
          JSON.stringify([availableTool, unavailableTool, agentTool]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
      if (url.endsWith('/api/v1/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions: null,
        });
      if (url.endsWith('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('[]', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => el.shadowRoot?.querySelector('.summary-strip') !== null,
      'Summary strip did not render'
    );

    const summary = el.shadowRoot?.querySelector('.summary-strip');
    const stripText = summary?.textContent?.replace(/\s+/g, ' ') || '';
    expect(stripText).to.contain('2 tools');
    expect(stripText).to.contain('1 of 2 enabled');
    expect(stripText).to.contain('1 unavailable');
    expect(stripText).to.not.contain('toolss');
    expect(stripText).to.not.contain('Total tools');

    const tooltip = el.shadowRoot?.querySelector(
      '.summary-strip sl-tooltip'
    ) as HTMLElement | null;
    expect(tooltip).to.exist;
    expect(tooltip?.getAttribute('content')).to.contain(
      'Requires a connected tracker'
    );
    expect(el.shadowRoot?.querySelector('.unavailable-note')).to.equal(null);

    const unavailableButton = tooltip?.querySelector(
      '.strip-count'
    ) as HTMLButtonElement | null;
    expect(unavailableButton?.getAttribute('aria-pressed')).to.equal('false');

    const contextTax = el.shadowRoot?.querySelector('.strip-note');
    expect(contextTax).to.exist;
    // Only enabled+supported tools contribute (1200), not unavailable (800).
    expect(contextTax?.textContent?.replace(/\s+/g, ' ')).to.contain(
      '~1,200 tokens'
    );
    expect(contextTax?.textContent).to.contain('to every request');
    expect(
      el.shadowRoot?.querySelector('sl-tab[panel="native"]')?.textContent
    ).to.contain('Native tools 1');
    const toolbarCount = el.shadowRoot
      ?.querySelector('list-toolbar [slot="count"]')
      ?.textContent?.replace(/\s+/g, ' ');
    expect(toolbarCount).to.contain('2 tools');
  });

  it('shares the first agent page per load and ignores late override names', async () => {
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const view = element as any;
    await waitUntil(() => view.governanceOverrideAgents.length === 1);
    let resolve!: (value: unknown) => void;
    const delayed = new Promise((done) => {
      resolve = done;
    });
    const pending = view._loadGovernanceDefaults(delayed);
    await waitUntil(() => view.governanceOverrideAgents.length === 0);
    accountAgents = [{ id: 'agent-override-1', display_name: 'Current' }];
    const requests = () =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).endsWith('/agents?limit=100'));
    expect(requests()).to.have.length(1);
    await (element as any).loadData();
    expect(requests()).to.have.length(2);

    await waitUntil(() => view.governanceOverrideAgents[0]?.name === 'Current');
    resolve({ items: [{ id: 'agent-override-1', display_name: 'Old' }] });
    await pending;
    expect(view.governanceOverrideAgents[0].name).to.equal('Current');
    expect(view.importAgents[0].display_name).to.equal('Current');
  });

  it('renders the native tool approvals account-default card with override links', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        element.shadowRoot?.querySelector('#native-approvals-override-list') !=
        null,
      'override list did not render'
    );
    await element.updateComplete;

    const card = element.shadowRoot?.querySelector(
      '#native-approvals-defaults-card'
    );
    expect(card).to.exist;
    expect(card?.textContent).to.not.include('\u2014');
    expect(card?.textContent?.replace(/\s+/g, ' ')).to.include(
      'Ask a human before running'
    );

    // Default (null) renders as enforce: switch on, no bypass notice.
    const switchEl = element.shadowRoot?.querySelector(
      '#native-approvals-default-switch'
    ) as any;
    expect(switchEl).to.exist;
    expect(switchEl.checked).to.be.true;

    // The override list resolves agent names and links to agent detail.
    const overrides = element.shadowRoot?.querySelector(
      '#native-approvals-override-list'
    );
    expect(overrides).to.exist;
    expect(overrides?.textContent).to.include('1 agent uses its own setting');
    const link = overrides?.querySelector('a');
    expect(link?.getAttribute('href')).to.equal(
      '/console/agents/agent-override-1'
    );
    expect(link?.textContent).to.contain('Claude Code Workspace');

    // Switching off persists via PUT with native_tool_approvals="off".
    await (element as any)._saveGovernanceDefaults({
      native_tool_approvals: 'off',
    });
    const putCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          String(call.args[0]).endsWith(
            '/api/v1/account/governance-defaults'
          ) && call.args[1]?.method === 'PUT'
      );
    expect(putCall).to.exist;
    expect(
      JSON.parse(String(putCall!.args[1]!.body)).native_tool_approvals
    ).to.equal('off');
  });

  it('shows the resolved default route name in the route select', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        !(element as any).loading &&
        (element as any).governanceDefaults !== null,
      'Tools view did not load governance defaults'
    );
    await element.updateComplete;

    const select = element.shadowRoot?.querySelector(
      '#native-approvals-default-workflow'
    );
    expect(select).to.exist;
    const options = Array.from(select!.querySelectorAll('sl-option'));
    expect(options.map((option) => option.getAttribute('value'))).to.deep.equal(
      ['', 'policy-2']
    );
    expect(options[0]?.textContent).to.include('Default route (Default)');
    expect(options[1]?.textContent).to.include('Security');
    for (const option of options) {
      expect(option.textContent).to.not.include('(account default)');
    }
  });

  it('hides the route select and shows a notice when approvals are off', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        !(element as any).loading &&
        (element as any).governanceDefaults !== null,
      'Tools view did not load governance defaults'
    );
    await element.updateComplete;

    await (element as any)._saveGovernanceDefaults({
      native_tool_approvals: 'off',
    });
    await element.updateComplete;

    expect(
      element.shadowRoot?.querySelector('#native-approvals-default-workflow')
    ).to.be.null;
    const notice = element.shadowRoot?.querySelector('.governance-notice');
    expect(notice).to.exist;
    expect(notice?.textContent).to.include('run without asking');

    await (element as any)._saveGovernanceDefaults({
      native_tool_approvals: 'enforce',
    });
    await element.updateComplete;

    expect(
      element.shadowRoot?.querySelector('#native-approvals-default-workflow')
    ).to.exist;
    expect(element.shadowRoot?.querySelector('.governance-notice')).to.be.null;
  });

  it('names an override agent the first list page did not return (B-14)', async () => {
    overrideAgentIds = ['agent-1', 'agent-retired', 'agent-gone'];
    accountAgents = [{ id: 'agent-1', display_name: 'Agent one' }];
    detailAgents = {
      'agent-retired': { id: 'agent-retired', display_name: 'Retired helper' },
    };
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        (
          element.shadowRoot?.querySelector('#native-approvals-override-list')
            ?.textContent || ''
        ).includes('Retired helper'),
      'override names did not resolve'
    );
    const overrides = element.shadowRoot!.querySelector(
      '#native-approvals-override-list'
    )!;
    const text = overrides.textContent || '';
    expect(text).to.include('Agent one');
    expect(text).to.include('Unnamed agent');
    expect(text).to.not.include('agent-gone');
    const unnamed = Array.from(overrides.querySelectorAll('a')).find(
      (link) => link.textContent?.trim() === 'Unnamed agent'
    )!;
    expect(unnamed.getAttribute('title')).to.equal('agent-gone');
    expect(unnamed.getAttribute('href')).to.equal('/console/agents/agent-gone');
  });

  it('caps the override list at 5 agents and links the remainder', async () => {
    overrideAgentIds = [
      'agent-1',
      'agent-2',
      'agent-3',
      'agent-4',
      'agent-5',
      'agent-6',
      'agent-7',
    ];
    accountAgents = overrideAgentIds.map((id, index) => ({
      id,
      display_name: `Agent ${index + 1}`,
    }));

    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        element.shadowRoot?.querySelector('#native-approvals-override-list') !=
        null,
      'override list did not render'
    );
    await element.updateComplete;

    const overrides = element.shadowRoot?.querySelector(
      '#native-approvals-override-list'
    );
    expect(overrides).to.exist;
    expect(overrides?.textContent).to.include('7 agents use their own setting');

    const links = Array.from(overrides!.querySelectorAll('a'));
    expect(links.length).to.equal(6);
    const agentLinks = links.slice(0, 5);
    agentLinks.forEach((agentLink, index) => {
      expect(agentLink.getAttribute('href')).to.equal(
        `/console/agents/agent-${index + 1}`
      );
    });
    const moreLink = links[5];
    expect(moreLink.getAttribute('href')).to.equal('/console/agents');
    expect(moreLink.textContent).to.include('and 2 more');
  });

  it('shows an inline error and reverts the switch when saving fails', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        !(element as any).loading &&
        (element as any).governanceDefaults !== null,
      'Tools view did not load governance defaults'
    );
    await element.updateComplete;

    failGovernancePut = true;

    const switchEl = element.shadowRoot?.querySelector(
      '#native-approvals-default-switch'
    ) as any;
    expect(switchEl).to.exist;
    expect(switchEl.checked).to.be.true;

    switchEl.checked = false;
    switchEl.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(
      () => !(element as any).savingGovernanceDefaults,
      'Save did not finish'
    );
    await element.updateComplete;

    const saveError = element.shadowRoot?.querySelector('.governance-error');
    expect(saveError).to.exist;
    expect(saveError?.textContent).to.include('Could not save');
    expect(switchEl.checked).to.be.true;
    expect((element as any).error).to.equal(null);
  });

  it('reverts the route select when saving fails', async () => {
    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () =>
        !(element as any).loading &&
        (element as any).governanceDefaults !== null,
      'Tools view did not load governance defaults'
    );
    await element.updateComplete;

    failGovernancePut = true;

    const select = element.shadowRoot?.querySelector(
      '#native-approvals-default-workflow'
    ) as HTMLSelectElement;
    expect(select).to.exist;
    expect(select.value || '').to.equal('');

    select.value = 'policy-2';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(
      () => !(element as any).savingGovernanceDefaults,
      'Save did not finish'
    );
    await element.updateComplete;

    expect(select.value || '').to.equal('');
    const saveError = element.shadowRoot?.querySelector('.governance-error');
    expect(saveError?.textContent).to.include('Could not save');
  });

  it('renders a retry fallback when governance defaults fail to load', async () => {
    failGovernanceGet = true;

    localStorage.setItem('preloop.tools.tab', 'native');
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(
      () => !(element as any).loading && (element as any).governanceLoadFailed,
      'Governance load failure was not recorded'
    );
    await element.updateComplete;

    const card = element.shadowRoot?.querySelector(
      '#native-approvals-defaults-card'
    );
    expect(card).to.exist;
    expect(card?.textContent).to.include('Could not load this setting');

    const governanceGetCalls = () =>
      fetchStub
        .getCalls()
        .filter(
          (call) =>
            String(call.args[0]).endsWith(
              '/api/v1/account/governance-defaults'
            ) &&
            String(
              (call.args[1] as RequestInit | undefined)?.method || 'GET'
            ).toUpperCase() === 'GET'
        );
    expect(governanceGetCalls().length).to.equal(1);

    const retry = card?.querySelector('a') as HTMLElement;
    expect(retry).to.exist;
    expect(retry.textContent).to.include('Retry');
    retry.click();

    await waitUntil(
      () => (element as any).governanceDefaults !== null,
      'Retry did not reload governance defaults'
    );
    await element.updateComplete;

    expect(governanceGetCalls().length).to.equal(2);
    expect(
      element.shadowRoot?.querySelector('#native-approvals-default-switch')
    ).to.exist;
  });

  it('does not write shared server configuration from tool events', async () => {
    const element = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(element as any).toolsContextLoading);
    const view = element as any;
    view.mcpServers = [
      { id: 'shared-server', is_shared: true, read_only: true },
    ];
    const tool = {
      ...view.tools[0],
      source: 'mcp',
      source_id: 'shared-server',
    };
    fetchStub.resetHistory();
    await view._handleToggleEnabled(
      new CustomEvent('toggle-enabled', { detail: { tool, isEnabled: false } })
    );
    expect(fetchStub.called).to.equal(false);
  });

  it('updates the tool identity after toggling enabled', async () => {
    const element = (await fixture(
      html`<tools-view></tools-view>`
    )) as ToolsView;

    await waitUntil(
      () => (element as any).tools?.length === 1,
      'Tools did not load'
    );
    await element.updateComplete;

    const editor = element.shadowRoot?.querySelector(
      'tools-editor-component'
    ) as HTMLElement;
    editor
      .shadowRoot!.querySelector<HTMLButtonElement>('.section-toggle')!
      .click();
    await waitUntil(() => editor.shadowRoot!.querySelector('tool-list-item'));
    const toolItem = editor.shadowRoot?.querySelector(
      'tool-list-item'
    ) as HTMLElement;
    expect(toolItem).to.exist;

    expect((element as any).tools[0].config_id).to.equal(null);

    // Step 1: toggle enabled (auto-creates config since config_id is null)
    toolItem.dispatchEvent(
      new CustomEvent('toggle-enabled', {
        detail: (element as any).tools[0],
        bubbles: true,
        composed: true,
      })
    );

    await waitUntil(
      () => (element as any).tools?.[0]?.config_id === 'cfg-1',
      'Tool config_id was not set after toggling enabled'
    );
    await element.updateComplete;

    const updatedTool = (element as any).tools[0];
    expect(updatedTool.config_id).to.equal('cfg-1');

    const toolConfigCreateCalls = fetchStub.getCalls().filter((c) => {
      const url = String(c.args[0]);
      const method = String(
        (c.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return url.endsWith('/api/v1/tool-configurations') && method === 'POST';
    });

    expect(toolConfigCreateCalls.length).to.equal(1);
    expect((element as any).error).to.equal(null);
  });
});

describe('ToolsView – tabs and toolbar', () => {
  let fetchStub: sinon.SinonStub;
  let tools: Record<string, unknown>[];
  let workflows: Record<string, unknown>[];
  let governanceDefaults: Record<string, unknown>;
  let failGovernanceGet: boolean;
  let holdGovernanceGet: Promise<Response> | null;
  let releaseHeldGovernance: ((response: Response) => void) | null;

  function makeTool(
    overrides: Record<string, unknown> = {}
  ): Record<string, unknown> {
    return {
      name: 'example_tool',
      description: 'Example tool',
      source: 'builtin',
      source_id: null,
      source_name: 'Built-in',
      schema: {},
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      access_rules: [],
      ...overrides,
    };
  }

  function stubLoadData() {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (
          (url.endsWith('/api/v1/tools') ||
            url.endsWith('/api/v1/tools/summary')) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify(tools), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (
          (url.endsWith('/api/v1/mcp-servers') ||
            url.endsWith('/api/v1/tool-sets')) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (
          url.endsWith('/api/v1/approval-routes?include_generated=false') &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify(workflows), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/features') && method === 'GET') {
          return new Response(JSON.stringify({ features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/ai-models') && method === 'GET') {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/auth/users/me') && method === 'GET') {
          return new Response(JSON.stringify({ id: 'user-1' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/account/governance-defaults')) {
          if (holdGovernanceGet) {
            return holdGovernanceGet;
          }
          if (failGovernanceGet) {
            return new Response(
              JSON.stringify({ detail: 'Simulated GET failure' }),
              { status: 500, headers: { 'Content-Type': 'application/json' } }
            );
          }
          return new Response(
            JSON.stringify({
              defaults: governanceDefaults,
              override_agent_ids: [],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/tool-configurations') && method === 'POST') {
          return new Response(JSON.stringify({ id: 'cfg-native-1' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (
          url.includes('/api/v1/tool-configurations/') &&
          url.endsWith('/access-rules') &&
          method === 'POST'
        ) {
          return new Response(
            JSON.stringify({ id: 'rule-native-1', action: 'require_approval' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/api/v1/tool-configurations/') && method === 'PUT') {
          return new Response(JSON.stringify({ id: 'cfg-native' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  }

  beforeEach(() => {
    localStorage.removeItem('preloop.tools.view_mode');
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    tools = [makeTool()];
    failGovernanceGet = false;
    holdGovernanceGet = null;
    releaseHeldGovernance = null;
    governanceDefaults = {
      native_tool_approvals: null,
      approval_workflow_id: null,
    };
    workflows = [
      {
        id: 'policy-1',
        name: 'Default',
        description: 'Default policy',
        approval_type: 'standard',
        is_default: true,
      },
      {
        id: 'policy-2',
        name: 'Security',
        description: 'Security policy',
        approval_type: 'standard',
        is_default: false,
      },
    ];
    fetchStub = sinon.stub(window, 'fetch');
    stubLoadData();
  });

  afterEach(() => {
    if (releaseHeldGovernance) {
      releaseHeldGovernance(
        new Response(JSON.stringify({ detail: 'teardown' }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        })
      );
      releaseHeldGovernance = null;
    }
    holdGovernanceGet = null;
    fetchStub.restore();
    localStorage.removeItem('preloop.tools.view_mode');
    localStorage.clear();
    window.history.replaceState({}, '', window.location.pathname);
    invalidateApiCaches();
  });

  it('opens a server from a filtered list and keeps that list on return', async () => {
    const servers = [
      {
        id: 'ops',
        name: 'Operations',
        status: 'active',
        auth_type: 'bearer',
        created_at: '2026-01-03T10:00:00Z',
        added_by: 'Example operator',
      },
      { id: 'docs', name: 'Documents', status: 'active', auth_type: 'none' },
    ];
    tools = ['search', 'execute'].map((name) =>
      makeTool({
        name,
        source: 'mcp',
        source_id: 'ops',
        source_name: 'Operations',
      })
    );
    fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () => new Response(JSON.stringify(servers)));
    history.replaceState(null, '', '/console/tools?mcp_q=execute');
    const page = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(page as any).toolsContextLoading);
    const editorRoot = () =>
      page.shadowRoot!.querySelector('tools-editor-component')!.shadowRoot!;
    const link =
      editorRoot().querySelector<HTMLAnchorElement>('a.server-link')!;
    expect(link.textContent).to.contain('Operations');
    history.pushState(null, '', link.href);
    page.onAfterEnter();
    await waitUntil(
      () => !!editorRoot().querySelector('[aria-label="Connection"]')
    );
    expect(editorRoot().textContent).to.contain('Example operator');
    expect(editorRoot().querySelectorAll('tool-list-item')).to.have.length(2);
    expect(
      page.shadowRoot!.querySelector('view-header')!.getAttribute('headerText')
    ).to.equal('Operations');
    const search = editorRoot().querySelector('sl-input')!;
    search.value = 'search';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(
      () => editorRoot().querySelectorAll('tool-list-item').length === 1
    );
    const item = editorRoot().querySelector('tool-list-item')!;
    item
      .shadowRoot!.querySelector<HTMLButtonElement>('.expand-toggle')!
      .click();
    await waitUntil(
      () => item.shadowRoot!.querySelector('code')?.textContent === 'search'
    );
    const back =
      page.shadowRoot!.querySelector<HTMLAnchorElement>('.back-to-tools')!;
    expect(new URL(back.href).searchParams.get('mcp_q')).to.equal('execute');
    history.replaceState(null, '', back.href);
    page.onAfterEnter();
    await waitUntil(
      () => !editorRoot().querySelector('[aria-label="Connection"]')
    );
    expect(editorRoot().querySelectorAll('tool-list-item')).to.have.length(1);
  });

  it('finds a disconnected server by name before it has any tools', async () => {
    fetchStub.withArgs('/api/v1/mcp-servers').callsFake(
      async () =>
        new Response(
          JSON.stringify([
            {
              id: 'ops',
              name: 'Operations',
              auth_type: 'oauth',
              connection_state: 'disconnected',
            },
          ])
        )
    );
    history.replaceState(null, '', '/console/tools?mcp_q=oper');
    const page = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(page as any).toolsContextLoading);
    expect(
      page
        .shadowRoot!.querySelector('tools-editor-component')!
        .shadowRoot!.querySelector('.server-link')?.textContent
    ).to.contain('Operations');
  });

  it('offers the server list for a stale detail link', async () => {
    history.replaceState(null, '', '/console/tools?server=removed');
    const page = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(page as any).toolsContextLoading);
    expect(page.shadowRoot!.textContent).to.contain(
      'This server is unavailable'
    );
    expect(page.shadowRoot!.querySelector('a.back-to-tools')).to.exist;
  });

  it('starts a large catalogue collapsed and restores only the chosen server', async () => {
    const servers = Array.from({ length: 7 }, (_, i) => ({
      id: `server-${i}`,
      name: `Example server ${i}`,
    }));
    tools = Array.from({ length: 450 }, (_, i) => {
      const server = servers[i % servers.length];
      return makeTool({
        name: `operation_${i}`,
        source: 'mcp',
        source_id: server.id,
        source_name: server.name,
      });
    });
    fetchStub
      .withArgs('/api/v1/mcp-servers')
      .callsFake(async () => new Response(JSON.stringify(servers)));
    async function openCatalogue() {
      const page = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !(page as any).toolsContextLoading);
      return page.shadowRoot!.querySelector('tools-editor-component')!
        .shadowRoot!;
    }
    const key = 'preloop.tools.openServers.user-1';
    try {
      const first = await openCatalogue();
      expect(first.querySelectorAll('.section-toggle')).to.have.length(7);
      expect(first.querySelectorAll('tool-list-item')).to.have.length(0);
      (first.querySelector('.section-toggle') as HTMLElement).click();
      await waitUntil(
        () => JSON.parse(localStorage.getItem(key) || '[]').length === 1
      );
      history.replaceState(null, '', location.pathname);
      const next = await openCatalogue();
      expect(
        next.querySelectorAll('.section-toggle[aria-expanded="true"]')
      ).to.have.length(1);
      expect(next.querySelectorAll('tool-list-item')).to.have.length(25);
    } finally {
      localStorage.removeItem(key);
    }
  });

  it('defaults to the MCP tab and restores the native tab from localStorage', async () => {
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    expect((el as any).activeTab).to.equal('mcp');
    const mcpTab = el.shadowRoot?.querySelector('sl-tab[panel="mcp"]');
    expect(mcpTab?.textContent).to.contain('MCP tools');
    el.remove();

    window.history.replaceState({}, '', window.location.pathname);
    localStorage.setItem('preloop.tools.tab', 'native');

    const restored = (await fixture(
      html`<tools-view></tools-view>`
    )) as ToolsView;
    await waitUntil(() => !(restored as any).loading, 'Still loading');
    await restored.updateComplete;

    expect((restored as any).activeTab).to.equal('native');
    expect(localStorage.getItem('preloop.tools.tab')).to.equal('native');
  });

  it('?tab=native opens the native tab', async () => {
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    expect((el as any).activeTab).to.equal('native');
    expect(localStorage.getItem('preloop.tools.tab')).to.equal('native');
  });

  it('native tab renders the defaults strip with the three stable ids', async () => {
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).governanceDefaults !== null,
      'Governance defaults did not load'
    );
    await el.updateComplete;

    expect(el.shadowRoot?.querySelector('#native-approvals-defaults-card')).to
      .exist;
    expect(el.shadowRoot?.querySelector('#native-approvals-default-switch')).to
      .exist;
    expect(el.shadowRoot?.querySelector('#native-approvals-default-workflow'))
      .to.exist;
    expect((el as any).activeTab).to.equal('native');
    expect(el.shadowRoot?.textContent).to.contain(
      'No native tool calls have reached Preloop yet'
    );
    expect(
      el.shadowRoot?.querySelector('sl-tab[panel="native"]')?.textContent
    ).to.contain('Native tools 0');
  });

  it('toolbar search narrows the tool list', async () => {
    tools = [
      makeTool({ name: 'alpha_search', description: 'First' }),
      makeTool({ name: 'beta_other', description: 'Second' }),
    ];

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 2,
      'Tools did not load'
    );
    await el.updateComplete;

    const toolbar = el.shadowRoot?.querySelector('list-toolbar') as HTMLElement;
    expect(toolbar).to.exist;
    expect(
      el.shadowRoot
        ?.querySelector('sl-select.status-filter')
        ?.getAttribute('label')
    ).to.equal('Status');
    expect(
      el.shadowRoot
        ?.querySelector('sl-select.server-filter')
        ?.getAttribute('label')
    ).to.equal('Server');
    expect(
      el.shadowRoot
        ?.querySelector('sl-select.rules-filter')
        ?.getAttribute('label')
    ).to.equal('Rules');
    expect(
      el.shadowRoot
        ?.querySelector('sl-select.workflow-filter')
        ?.getAttribute('label')
    ).to.equal('Route');
    toolbar.dispatchEvent(
      new CustomEvent('search-change', {
        detail: { value: 'alpha' },
        bubbles: true,
        composed: true,
      })
    );
    expect((el as any)._getFilteredTools()).to.have.lengthOf(2);
    await waitUntil(() => (el as any).filters.query === 'alpha');
    await el.updateComplete;

    const names = ((el as any)._getFilteredTools() as { name: string }[]).map(
      (tool) => tool.name
    );
    expect(names).to.deep.equal(['alpha_search']);
    (el as any).filters = { ...(el as any).filters, servers: ['preloop'] };
    await el.updateComplete;
    expect(toolbar.querySelector('[slot=count]')?.textContent).to.contain(
      'Built-in · 1 of 2 tools'
    );
  });

  it('workflow filter shows only tools whose rules use that workflow', async () => {
    tools = [
      makeTool({
        name: 'secured_tool',
        access_rules: [
          {
            id: 'rule-1',
            action: 'require_approval',
            is_enabled: true,
            approval_workflow_id: 'policy-2',
          },
        ],
      }),
      makeTool({ name: 'open_tool', access_rules: [] }),
    ];

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 2,
      'Tools did not load'
    );
    await el.updateComplete;

    const select = el.shadowRoot?.querySelector(
      'sl-select.workflow-filter'
    ) as HTMLSelectElement;
    expect(select).to.exist;
    select.value = 'policy-2';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;

    const names = ((el as any)._getFilteredTools() as { name: string }[]).map(
      (tool) => tool.name
    );
    expect(names).to.deep.equal(['secured_tool']);
  });

  for (const connected of ['agent', 'client']) {
    it(`folds completed setup for a connected ${connected} and remembers the member's choice`, async () => {
      const previous = location.href;
      const path = '/console/tools?setup=mcp';
      const reply = (path: RegExp, data: unknown): void => {
        fetchStub
          .withArgs(sinon.match(path))
          .callsFake(async () => Response.json(data));
      };
      reply(/mcp-servers$/, [
        {
          id: 'calendar',
          name: 'Calendar',
          status: 'active',
          auth_type: 'none',
        },
      ]);
      reply(/agents[?]/, {
        items:
          connected === 'agent'
            ? [
                {
                  id: 'example',
                  lifecycle_state: 'active',
                  mcp_proxy_configured: true,
                },
              ]
            : [],
      });
      reply(
        /connected-mcp-clients$/,
        connected === 'client' ? [{ client_id: 'example' }] : []
      );
      const mount = async (id: string, url = path): Promise<ShadowRoot> => {
        history.replaceState({}, '', url);
        invalidateApiCaches();
        reply(/users\/me$/, { id });
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        await waitUntil(() => !(el as any).toolsContextLoading);
        return el.shadowRoot!;
      };
      try {
        const first = await mount('first');
        await waitUntil(() => !!first.querySelector('[data-setup-guide]'));
        expect(first.querySelector('mcp-connection-setup')).to.be.null;
        const link = first.querySelector<HTMLElement>('[data-setup-guide]')!;
        expect(link.textContent?.trim()).to.equal('Setup guide');
        link.click();
        await waitUntil(() => !!first.querySelector('mcp-connection-setup'));
        first.host.remove();
        const again = await mount('first', '/console/tools');
        await waitUntil(() => (again.host as any).mcpSetupComplete);
        const setup = again.querySelector('mcp-connection-setup')!;
        setup.dispatchEvent(
          new CustomEvent('setup-select-server', { detail: 'calendar' })
        );
        await (again.host as ToolsView).updateComplete;
        expect(again.querySelector('mcp-connection-setup')).to.have.property(
          'serverId',
          'calendar'
        );
        again.host.remove();
        const personal = await mount(
          'first',
          '/console/tools?connect=calendar'
        );
        await waitUntil(() => (personal.host as any).mcpSetupComplete);
        expect(personal.querySelector('mcp-connection-setup')).to.be.null;
        personal.host.remove();
        const second = await mount('second');
        await waitUntil(() => !!second.querySelector('[data-setup-guide]'));
        second.host.remove();
        const reopened = await mount('first');
        await waitUntil(() => (reopened.host as any).mcpSetupComplete);
        reopened
          .querySelector('mcp-connection-setup')!
          .dispatchEvent(new CustomEvent('setup-close'));
        await waitUntil(() => !!reopened.querySelector('[data-setup-guide]'));
        expect(new URLSearchParams(location.search).has('setup')).to.equal(
          false
        );
        reopened.host.remove();
        const closed = await mount('first');
        await waitUntil(() => !!closed.querySelector('[data-setup-guide]'));
      } finally {
        history.replaceState({}, '', previous);
      }
    });
  }

  it('keeps setup open without a connected caller or when resuming a selected service', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?setup=mcp');
    fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () =>
      Response.json([
        {
          id: 'example',
          name: 'Calendar',
          status: 'active',
          auth_type: 'none',
        },
      ])
    );
    const clients = fetchStub
      .withArgs('/api/v1/connected-mcp-clients')
      .callsFake(async () => Response.json([]));
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => clients.called);
      expect(el.shadowRoot!.querySelector('mcp-connection-setup')).to.exist;
      el.remove();
      history.replaceState(
        {},
        '',
        '/console/tools?setup=mcp&setup_service=example'
      );
      clients.callsFake(async () => Response.json([{ client_id: 'example' }]));
      const resumed = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => (resumed as any).mcpSetupComplete);
      expect(
        resumed.shadowRoot!.querySelector('mcp-connection-setup')
      ).to.have.property('serverId', 'example');
    } finally {
      history.replaceState({}, '', previous);
    }
  });

  it('opens MCP setup from Tools and keeps the connected clients deep link', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?tab=clients');
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const root = el.shadowRoot!;
      expect(root.querySelector('connected-mcp-clients')).to.exist;
      root.querySelector<HTMLElement>('[data-mcp-setup]')!.click();
      await waitUntil(() => !!root.querySelector('mcp-connection-setup'));
      expect(new URLSearchParams(location.search).get('setup')).to.equal('mcp');
      expect(root.querySelector('connected-mcp-clients')).to.exist;
      history.replaceState({}, '', '/console/tools?setup=access&tab=clients');
      el.onAfterEnter();
      await el.updateComplete;
      expect(root.querySelector('mcp-connection-setup')).to.be.null;
      expect(root.querySelector('connected-mcp-clients')).to.exist;
      expect(new URLSearchParams(location.search).get('setup')).to.equal(
        'access'
      );
    } finally {
      history.replaceState({}, '', previous);
    }
  });

  it('resumes a saved MCP service when the add dialog closes before provider sign-in', async () => {
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () =>
        Response.json({ id: 'user-1', account_id: 'account' })
      );
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?setup=mcp');
    const saved = {
      id: 'saved-service',
      name: 'Example service',
      url: 'https://service.example.com/mcp',
      status: 'active',
      auth_type: 'oauth',
      connection_state: 'disconnected',
    };
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const root = el.shadowRoot!;
      const setup = root.querySelector('mcp-connection-setup')!;
      await waitUntil(
        () => !!setup.shadowRoot?.textContent?.includes('No service added yet')
      );
      [...setup.shadowRoot!.querySelectorAll('sl-button')]
        .find((button) => button.textContent?.trim() === 'Add a service')!
        .click();
      await waitUntil(() => !!root.querySelector('mcp-server-form'));
      const form = root.querySelector('mcp-server-form')!;
      Object.assign(form, { server: saved });
      fetchStub.withArgs('/api/v1/mcp-servers').callsFake(
        async () =>
          new Response(JSON.stringify([saved]), {
            headers: { 'Content-Type': 'application/json' },
          })
      );
      form.dispatchEvent(
        new CustomEvent('close-modal', { detail: { success: false } })
      );
      await waitUntil(
        () =>
          new URLSearchParams(location.search).get('setup_service') === saved.id
      );
      expect(root.querySelector('mcp-server-form')).to.be.null;
      expect(setup.shadowRoot!.textContent).to.contain(
        'provider sign-in is required'
      );
    } finally {
      sessionStorage.removeItem('preloop.tools.mcpSetup');
      history.replaceState({}, '', previous);
    }
  });

  it('does not reopen an abandoned guide on an unrelated OAuth return', async () => {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?setup=mcp');
    try {
      const abandoned = await fixture<ToolsView>(
        html`<tools-view></tools-view>`
      );
      sessionStorage.setItem('preloop.tools.mcpSetup', 'discovery:old-service');
      abandoned.remove();
      expect(sessionStorage.getItem('preloop.tools.mcpSetup')).to.be.null;
      history.replaceState({}, '', '/console/tools#setup_mcp=success');
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      expect(el.shadowRoot!.querySelector('mcp-connection-setup')).to.be.null;
    } finally {
      sessionStorage.removeItem('preloop.tools.mcpSetup');
      history.replaceState({}, '', previous);
    }
  });

  it('uses the server lookup identity for the OAuth recovery resume marker', async () => {
    const previous = location.href;
    const id = 'abcdef00-0000-4000-8000-000000000022';
    const callbackId = id.toUpperCase();
    history.replaceState(
      {},
      '',
      '/console/tools?setup=mcp#setup_mcp=error&stage=discovery&server=' +
        callbackId
    );
    fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () =>
      Response.json([
        {
          id,
          name: 'Example service',
          status: 'active',
          auth_type: 'oauth',
          connection_mode: 'shared',
        },
      ])
    );
    fetchStub.withArgs('/api/v1/mcp-servers/' + callbackId).callsFake(
      async () =>
        new Response(
          JSON.stringify({
            id,
            name: 'Example service',
            url: 'https://service.example.com/mcp',
            status: 'active',
            auth_type: 'oauth',
          }),
          { headers: { 'Content-Type': 'application/json' } }
        )
    );
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const root = el.shadowRoot!;
      await waitUntil(() =>
        root.querySelector('sl-alert[variant="danger"] sl-button')
      );
      [...root.querySelectorAll('sl-button')]
        .find((button) => button.textContent?.trim() === 'Edit connection')!
        .click();
      await waitUntil(() => !!root.querySelector('mcp-server-form'));
      expect(sessionStorage.getItem('preloop.tools.mcpSetup')).to.equal(
        'discovery:' + id
      );
    } finally {
      sessionStorage.removeItem('preloop.tools.mcpSetup');
      history.replaceState({}, '', previous);
    }
  });

  it('reopens the saved server after a discovery OAuth callback', async () => {
    const previous = location.href;
    sessionStorage.setItem('preloop.tools.mcpSetup', 'discovery:');
    rememberRuleSuggestions('example-service');
    history.replaceState({}, '', '/console/tools#setup_mcp=success');
    try {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const setup = el.shadowRoot!.querySelector(
        'mcp-connection-setup'
      ) as HTMLElement & { serverId: string };
      expect(setup.serverId).to.equal('example-service');
      expect(new URLSearchParams(location.search).get('setup')).to.equal('mcp');
      expect(el.shadowRoot!.querySelector('mcp-server-form')).to.be.null;
    } finally {
      sessionStorage.removeItem('preloop.pendingRuleSuggestions');
      sessionStorage.removeItem('preloop.tools.mcpSetup');
      history.replaceState({}, '', previous);
    }
  });

  it('keeps guided Classic discovery and managed setup on the verified selection', async () => {
    const reply = (path: string, value: unknown): void => {
      fetchStub
        .withArgs('/api/v1/' + path)
        .callsFake(async () => Response.json(value));
    };
    reply('auth/users/me', {
      id: 'member',
      account_id: 'account',
      permissions: ['view_tools', 'manage_own_agents', 'manage_account'],
    });
    reply('tool-sets/mine', { can_manage: true, assignments: [] });
    reply('mcp-servers', [
      { id: 'service', name: 'Service', status: 'active' },
    ]);
    reply('tools/summary', [
      {
        source: 'mcp',
        source_id: 'service',
        name: 'list_items',
        is_enabled: true,
      },
    ]);
    reply('tool-sets', [
      {
        id: 'selection',
        name: 'Documents',
        slug: 'docs',
        enabled: true,
        members: [{ mcp_server_id: 'service', tool_name: 'list_items' }],
      },
    ]);
    reply('tool-sets/callers', []);
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !el['toolsContextLoading']);
    el.shadowRoot!.querySelector<HTMLElement>('[data-mcp-setup]')!.click();
    await el.updateComplete;
    const root = el.shadowRoot!.querySelector(
      'mcp-connection-setup'
    )!.shadowRoot!;
    const pick = async (value: string): Promise<void> => {
      const selector = 'select:has(option[value="' + value + '"])';
      await waitUntil(() => root.querySelector(selector));
      const select = root.querySelector<HTMLSelectElement>(selector)!;
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    await pick('service');
    await pick('docs');
    await waitUntil(() => root.querySelector('sl-copy-button'));
    const toggle = root.querySelector<HTMLInputElement>('sl-switch')!;
    expect(toggle).to.exist;
    expect(toggle.checked).to.be.false;
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    const url = location.origin + '/mcp/v1/sets/docs/discovery';
    await waitUntil(
      () =>
        root.querySelector<HTMLInputElement>('sl-copy-button')?.value === url
    );
    root.querySelector<HTMLElement>('[data-managed]')!.click();
    await waitUntil(() =>
      root
        .querySelector('preloop-deploy-wizard')
        ?.shadowRoot?.querySelector('section.notice')
        ?.textContent?.includes(url)
    );
    expect(
      fetchStub.getCalls().filter((c) => (c.args[1]?.method ?? 'GET') !== 'GET')
    ).to.be.empty;
  });

  for (const change of ['denied', 'changed viewer', 'missing set']) {
    it(
      'keeps an explicit Classic choice through refresh and removes controls on ' +
        change,
      async () => {
        await setViewport({ width: 390, height: 844 });
        try {
          const docs = {
            id: 'selection',
            slug: 'docs',
            name: 'Documents',
            enabled: true,
            members: [],
          };
          let changed = false;
          fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
            Response.json({
              id: changed && change === 'changed viewer' ? 'other' : 'self',
              account_id: 'account',
              permissions: ['view_tools'],
            })
          );
          fetchStub
            .withArgs('/api/v1/tool-sets/mine')
            .callsFake(async () =>
              changed && change === 'denied'
                ? Response.json({}, { status: 403 })
                : Response.json({ can_manage: true, assignments: [] })
            );
          fetchStub
            .withArgs('/api/v1/tool-sets')
            .callsFake(async () =>
              changed && change === 'denied'
                ? Response.json({}, { status: 403 })
                : Response.json(
                    changed && change === 'missing set' ? [] : [docs]
                  )
            );
          const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
          const host = el.shadowRoot!;
          const choice = () =>
            host
              .querySelector('tool-sets-panel')
              ?.shadowRoot?.querySelector<HTMLSelectElement>(
                'select:has(option[value=selection])'
              );
          await waitUntil(() => choice());
          choice()!.value = 'selection';
          choice()!.dispatchEvent(new Event('change'));
          await waitUntil(() => el['selectedToolSet']?.id === docs.id);
          host.querySelector<HTMLElement>('[data-mcp-setup]')!.click();
          const guide = () =>
            host.querySelector('mcp-connection-setup')?.shadowRoot;
          await waitUntil(() => guide());
          const refresh = async (): Promise<void> => {
            [...guide()!.querySelectorAll('sl-button')]
              .find((b) => b.textContent?.includes('Refresh setup status'))!
              .click();
            await waitUntil(() => !el['refreshing']);
            await el.updateComplete;
          };
          await refresh();
          const launch = () =>
            [...host.querySelectorAll('sl-button')]
              .find((item) => item.textContent?.includes('Connect an agent'))!
              .click();
          launch();
          const dialog = host.querySelector('mcp-setup-dialog')!;
          await waitUntil(
            () => dialog.open && dialog.shadowRoot?.querySelector('pre')
          );
          expect(
            dialog.shadowRoot!.querySelector('pre')?.textContent
          ).to.include('/mcp/v1/sets/docs');
          expect(
            dialog.shadowRoot!.querySelector('[data-selection]')?.textContent
          ).to.include(docs.name);
          dialog.dispatchEvent(new Event('close'));
          await el.updateComplete;
          changed = true;
          await refresh();
          const control = host.querySelector('[data-connect-agent]')!;
          expect(control).to.have.property('disabled', true);
          launch();
          await el.updateComplete;
          await dialog.updateComplete;
          expect(dialog.open).to.be.false;
          expect(dialog.setSlug).to.equal('');
          expect(dialog.setId).to.equal('');
          expect(host.querySelector('[role=alert]')?.textContent).to.contain(
            'selected tool set'
          );
          expect(
            dialog.shadowRoot!.querySelector(
              'pre,sl-copy-button,sl-select,preloop-deploy-wizard'
            )
          ).to.be.null;
          expect(
            fetchStub
              .getCalls()
              .filter((c) => (c.args[1]?.method ?? 'GET') !== 'GET')
          ).to.be.empty;
        } finally {
          await setViewport({ width: 1280, height: 900 });
        }
      }
    );
  }

  it('withholds Classic commands when assigned access cannot be verified', async () => {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !el['toolsContextLoading']);
    el['showSetupDialog'] = true;
    await el.updateComplete;
    const root = el.shadowRoot!.querySelector('mcp-setup-dialog')!.shadowRoot!;
    expect(root.querySelector('[role=alert]')?.textContent).to.include(
      'Could not verify'
    );
    expect(root.querySelector('sl-switch,sl-copy-button,sl-select')).to.be.null;
  });

  it('connect an agent opens the setup dialog', async () => {
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: false, assignments: [] })
      );
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    const button = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((item) => item.textContent?.includes('Connect an agent')) as
      HTMLElement | undefined;
    expect(button).to.exist;
    button!.click();
    await el.updateComplete;

    expect((el as any).showSetupDialog).to.equal(true);
    const dialog = el.shadowRoot?.querySelector('mcp-setup-dialog');
    expect(dialog).to.exist;
    expect((dialog as any).open).to.equal(true);
    await waitUntil(() => dialog?.shadowRoot?.querySelector('sl-switch'));
  });

  it('add MCP server opens the server form', async () => {
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    const button = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((item) => item.textContent?.includes('Add MCP server')) as
      HTMLElement | undefined;
    expect(button).to.exist;
    button!.click();
    await el.updateComplete;

    expect((el as any).isAddingMCPServer).to.equal(true);
    expect(el.shadowRoot?.querySelector('mcp-server-form')).to.exist;
  });

  for (const permissions of [
    ['view_approvals'],
    ['view_approvals', 'view_policies'],
  ]) {
    it(
      'loads Classic routes without Tools access for ' + permissions.join(', '),
      async () => {
        const previous = location.href;
        history.replaceState({}, '', '/console/inbox/approval-routes');
        fetchStub
          .withArgs('/api/v1/auth/users/me')
          .callsFake(async () => Response.json({ id: 'user-1', permissions }));
        fetchStub
          .withArgs('/api/v1/tools/summary')
          .callsFake(async () => Response.json({}, { status: 403 }));
        try {
          const view = await fixture<ToolsView>(
            html`<tools-view></tools-view>`
          );
          await waitUntil(() => !view['loading']);
          await view.updateComplete;
          const list = view.shadowRoot!.querySelector('.workflows-list');
          expect(list?.textContent).to.contain('Security');
          expect(list?.querySelector('[data-workflow-new]')).to.be.null;
          expect(fetchStub.calledWith('/api/v1/tools/summary')).to.be.false;
          expect(fetchStub.calledWith('/api/v1/mcp-servers')).to.be.false;
        } finally {
          history.replaceState({}, '', previous);
        }
      }
    );
  }

  it('links from Tools to the Classic approval route editor', async () => {
    const tools = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !tools['loading']);
    const link = tools.shadowRoot!.querySelector(
      'a[href="/console/inbox/approval-routes"]'
    );
    expect(link?.textContent?.trim()).to.equal('Approval routes');
    expect(tools.shadowRoot!.querySelector('sl-tab[panel="workflows"]')).to.be
      .null;
    const previous = location.href;
    history.replaceState({}, '', '/console/inbox/approval-routes');
    let el: ToolsView;
    try {
      el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !!el.shadowRoot?.querySelector('.workflows-list'));
    } finally {
      history.replaceState({}, '', previous);
    }
    const menu = el.shadowRoot?.querySelector('.workflows-list');
    expect(menu).to.exist;
    expect(menu?.querySelector('sl-button[data-workflow-delete]')).to.be.null;
    expect(menu?.querySelector('sl-menu-item[data-workflow-delete="policy-2"]'))
      .to.exist;
    const editItem = menu?.querySelector(
      'sl-button[data-workflow-edit="policy-2"]'
    ) as HTMLElement;
    expect(editItem).to.exist;
    editItem.click();
    await el.updateComplete;

    expect((el as any).showPolicyDialog).to.equal(true);
    expect((el as any).editingPolicy?.id).to.equal('policy-2');

    (el as any)._closePolicyDialog();
    await el.updateComplete;

    const newItem = menu?.querySelector(
      'sl-button[data-workflow-new]'
    ) as HTMLElement;
    expect(newItem).to.exist;
    newItem.click();
    await el.updateComplete;

    expect((el as any).showPolicyDialog).to.equal(true);
    expect((el as any).editingPolicy).to.equal(null);
  });

  it('view toggle persists to preloop.tools.view_mode', async () => {
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    const toolbar = el.shadowRoot?.querySelector(
      'list-toolbar'
    ) as HTMLElement & {
      view: string;
      views: string[];
    };
    expect(toolbar).to.exist;
    expect(toolbar.views).to.deep.equal(['cards']);
    expect(toolbar.view).to.equal('cards');
    expect(toolbar.shadowRoot?.querySelector('sl-button-group')).to.equal(null);

    toolbar.dispatchEvent(
      new CustomEvent('view-change', {
        detail: { value: 'list' },
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;

    expect(localStorage.getItem('preloop.tools.view_mode')).to.equal('list');
    expect((el as any).viewMode).to.equal('list');
  });

  it('strip counts set and clear the matching filter', async () => {
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;

    const enabled = [
      ...(el.shadowRoot?.querySelectorAll('.strip-count') || []),
    ].find((button) => button.textContent?.includes('enabled')) as
      HTMLButtonElement | undefined;
    expect(enabled).to.exist;
    enabled!.click();
    await el.updateComplete;

    expect((el as any).filters.statuses).to.deep.equal(['enabled']);
    expect(enabled!.getAttribute('aria-pressed')).to.equal('true');

    const toolsCount = [
      ...(el.shadowRoot?.querySelectorAll('.strip-count') || []),
    ].find((button) =>
      /^\s*\d+\s+tools?\s*$/.test(button.textContent || '')
    ) as HTMLButtonElement | undefined;
    expect(toolsCount).to.exist;
    toolsCount!.click();
    await el.updateComplete;

    expect((el as any).filters.statuses).to.deep.equal([]);
    expect(toolsCount!.getAttribute('aria-pressed')).to.equal('true');
    expect(enabled!.getAttribute('aria-pressed')).to.equal('false');
  });

  it('labels the enabled count against the total and skips unavailable tools', async () => {
    tools = [
      makeTool({ name: 'on_a' }),
      makeTool({ name: 'off_b', is_enabled: false }),
      makeTool({ name: 'gone_c', is_supported: false }),
    ];
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 3,
      'Tools did not load'
    );
    await el.updateComplete;
    const strip = el
      .shadowRoot!.querySelector('.summary-strip')!
      .textContent!.replace(/\s+/g, ' ');
    expect(strip).to.contain('1 of 3 enabled');
    const editor = el.shadowRoot!.querySelector(
      'tools-editor-component'
    ) as LitElement;
    await editor.updateComplete;
    expect(
      editor
        .shadowRoot!.querySelector('[data-testid="group-count"]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('1 of 3 enabled');
  });

  it('search matches names, server names and descriptions', async () => {
    tools = [
      makeTool({
        name: 'stripe_api_read',
        description: 'see stripe_api_write',
      }),
      makeTool({ name: 'stripe_api_write', description: 'Write' }),
      makeTool({ name: 'unrelated', description: 'Nothing' }),
    ];
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 3,
      'Tools did not load'
    );
    (el as any)._setFilterValues({ query: 'api_write' });
    const names = (q: string) => {
      (el as any)._setFilterValues({ query: q });
      return ((el as any)._getFilteredTools() as { name: string }[])
        .map((tool) => tool.name)
        .sort();
    };
    expect(names('api_write')).to.deep.equal([
      'stripe_api_read',
      'stripe_api_write',
    ]);
    // Typing the section name lists that section's tools.
    expect(names('built-in')).to.have.lengthOf(3);
    expect(names('zzz')).to.deep.equal([]);
  });

  it('native search matches raw adapter ids and labels', async () => {
    tools = [
      makeTool({ name: 'Bash', source: 'agent', adapters: ['claude-code'] }),
      makeTool({ name: 'Run', source: 'agent', adapters: ['custom-agent'] }),
    ];
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 2,
      'Tools did not load'
    );
    const names = (q: string) => {
      (el as any)._setNativeFilterValues({ query: q });
      return ((el as any)._getFilteredNativeTools() as { name: string }[]).map(
        (tool) => tool.name
      );
    };
    expect(names('claude-code')).to.deep.equal(['Bash']);
    expect(names('claude code')).to.deep.equal(['Bash']);
    expect(names('custom-agent')).to.deep.equal(['Run']);
  });

  it('shows active filters as chips that remove one or all', async () => {
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?mcp_q=alpha&mcp_status=enabled&mcp_rule=with_rules`
    );
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;
    const chips = () =>
      Array.from(
        el.shadowRoot!.querySelectorAll('[data-testid="filter-chip"]')
      ).map((chip) => chip.textContent!.trim());
    expect(chips()).to.deep.equal([
      'Search: "alpha"',
      'Status: Enabled',
      'Rules: With rules',
    ]);
    el.shadowRoot!.querySelectorAll(
      '[data-testid="filter-chip"]'
    )[1].dispatchEvent(new CustomEvent('sl-remove'));
    await el.updateComplete;
    expect(chips()).to.deep.equal(['Search: "alpha"', 'Rules: With rules']);
    expect(window.location.search).not.to.contain('mcp_status');
    (
      el.shadowRoot!.querySelector(
        '[data-testid="clear-all-filters"]'
      ) as HTMLElement
    ).click();
    await el.updateComplete;
    expect(chips()).to.deep.equal([]);
    expect(window.location.search).not.to.contain('mcp_q');
  });

  it('keeps sort and open sections in the URL across a reload', async () => {
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?mcp_sort=name&mcp_open=builtin`
    );
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;
    const editor = el.shadowRoot!.querySelector(
      'tools-editor-component'
    ) as any;
    expect(editor.sort).to.equal('name');
    expect(editor.openSections).to.deep.equal(['builtin']);
    editor.dispatchEvent(
      new CustomEvent('sections-change', {
        detail: { open: [], closed: ['builtin'] },
      })
    );
    await el.updateComplete;
    expect(window.location.search).to.contain('mcp_closed=builtin');
    expect(window.location.search).to.contain('mcp_sort=name');
    expect(window.location.search).not.to.contain('mcp_open');
  });

  it('focuses the search box on "/"', async () => {
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Still loading');
    await el.updateComplete;
    const toolbar = el.shadowRoot!.querySelector('list-toolbar') as LitElement;
    await toolbar.updateComplete;
    document.body.dispatchEvent(
      new KeyboardEvent('keydown', { key: '/', bubbles: true, composed: true })
    );
    const input = toolbar.shadowRoot!.querySelector('sl-input')!;
    expect(toolbar.shadowRoot!.activeElement).to.equal(input);
  });

  function makeNativeTool(
    overrides: Record<string, unknown> = {}
  ): Record<string, unknown> {
    return {
      name: 'Bash',
      description: 'Run a shell command inside the Claude Code agent.',
      source: 'agent',
      source_id: null,
      source_name: 'Agent',
      adapters: ['Claude Code'],
      parameters: {
        command: { type: 'string', description: 'Shell command to execute' },
        description: { type: 'string', description: 'Short explanation' },
        timeout: { type: 'integer', description: 'Timeout in milliseconds' },
      },
      schema: {
        type: 'object',
        properties: {
          command: { type: 'string', description: 'Shell command to execute' },
          description: { type: 'string', description: 'Short explanation' },
          timeout: { type: 'integer', description: 'Timeout in milliseconds' },
        },
      },
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      access_rules: [],
      ...overrides,
    };
  }

  async function nativeNoRulesText(el: ToolsView): Promise<string | undefined> {
    await waitUntil(() => {
      const nativeEditor = el.shadowRoot?.querySelector(
        'sl-tab-panel[name="native"] tools-editor-component'
      ) as LitElement | null;
      return Boolean(nativeEditor?.shadowRoot?.querySelector('tool-list-item'));
    }, 'Native tool row did not render');
    const nativeEditor = el.shadowRoot?.querySelector(
      'sl-tab-panel[name="native"] tools-editor-component'
    ) as LitElement;
    await nativeEditor.updateComplete;
    const item = nativeEditor.shadowRoot?.querySelector(
      'tool-list-item'
    ) as LitElement;
    await item.updateComplete;
    return item.shadowRoot
      ?.querySelector('.no-rules')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim();
  }

  it('native tab lists agent-source tools from the API and opens the rule editor with the tool parameters', async () => {
    tools = [
      makeTool(),
      makeNativeTool(),
      makeNativeTool({
        name: 'Edit',
        adapters: ['Claude Code', 'Cursor'],
        parameters: {
          file_path: {
            type: 'string',
            description: 'Path of the file to edit',
          },
        },
        schema: {
          type: 'object',
          properties: {
            file_path: {
              type: 'string',
              description: 'Path of the file to edit',
            },
          },
        },
      }),
    ];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 3,
      'Tools did not load'
    );
    await el.updateComplete;

    expect(
      el.shadowRoot?.querySelector('sl-tab[panel="native"]')?.textContent
    ).to.contain('Native tools 2');
    expect(
      el.shadowRoot?.querySelector('sl-tab[panel="mcp"]')?.textContent
    ).to.contain('MCP tools 1');
    expect(el.shadowRoot?.querySelector('.native-empty')).to.equal(null);
    expect(el.shadowRoot?.querySelector('.native-toolbar')).to.exist;
    const nativeToolbar = el.shadowRoot?.querySelector(
      '.native-toolbar list-toolbar'
    ) as HTMLElement & { views: string[]; view: string };
    expect(nativeToolbar.views).to.deep.equal(['cards']);
    expect(nativeToolbar.view).to.equal('cards');
    expect(nativeToolbar.shadowRoot?.querySelector('sl-button-group')).to.equal(
      null
    );

    const strip = el.shadowRoot?.querySelector('.summary-strip');
    expect(strip?.textContent?.replace(/\s+/g, ' ')).to.contain('2 tools ');

    const nativeEditor = el.shadowRoot?.querySelector(
      'sl-tab-panel[name="native"] tools-editor-component'
    ) as LitElement & { family: string; tools: { name: string }[] };
    expect(nativeEditor).to.exist;
    expect(nativeEditor.family).to.equal('native');
    expect(nativeEditor.tools.map((tool) => tool.name)).to.deep.equal([
      'Bash',
      'Edit',
    ]);
    expect(nativeEditor.shadowRoot?.textContent).to.contain('Claude Code');

    const bashItem = [
      ...(nativeEditor.shadowRoot?.querySelectorAll('tool-list-item') || []),
    ].find(
      (item) =>
        (item as LitElement & { tool?: { name: string } }).tool?.name === 'Bash'
    ) as (LitElement & { tool?: { name: string } }) | undefined;
    expect(bashItem).to.exist;
    (
      bashItem!.shadowRoot?.querySelector('.tool-header') as HTMLElement
    ).click();
    await el.updateComplete;
    await nativeEditor.updateComplete;
    await bashItem!.updateComplete;

    const ladder = bashItem!.shadowRoot!.querySelector(
      'tool-rule-ladder'
    ) as LitElement & { tool: ToolWithRules };
    expect(ladder).to.exist;
    expect(Object.keys(ladder.tool.parameters || {})).to.deep.equal([
      'command',
      'description',
      'timeout',
    ]);
    const go = sinon.stub(Router, 'go').returns(false);
    try {
      ladder.shadowRoot!.querySelector<HTMLButtonElement>('.add')!.click();
      await waitUntil(() => go.called);
      const url = new URL(String(go.firstCall.args[0]), location.origin);
      expect(url.pathname).to.equal('/console/rule-editor');
      expect(url.searchParams.get('tool')).to.equal('Bash');
      expect(url.searchParams.get('source')).to.equal('agent');
      expect(url.searchParams.get('step')).to.equal('when');
    } finally {
      go.restore();
    }
  });

  it('counts only enabled rules as "with rules", as the rows do (B-16)', async () => {
    tools = [
      makeNativeTool({
        access_rules: [
          {
            id: 'rule-off',
            action: 'deny',
            is_enabled: false,
            condition_expression: null,
            priority: 0,
          },
        ],
      }),
      makeNativeTool({ name: 'Edit' }),
    ];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).governanceDefaults !== null,
      'Governance defaults did not load'
    );
    await el.updateComplete;
    const strip = el.shadowRoot?.querySelector('.native-summary-strip');
    expect(strip?.textContent?.replace(/\s+/g, ' ')).to.include('0 with rules');
  });

  it('native tab summary strip states the counts and the account default', async () => {
    // B-T2: the Native tab ran a different toolbar pattern from MCP and never
    // stated the default that governs a ruleless row.
    tools = [
      makeNativeTool(),
      makeNativeTool({ name: 'Edit' }),
      makeNativeTool({ name: 'Write', is_enabled: false }),
    ];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).governanceDefaults !== null,
      'Governance defaults did not load'
    );
    await el.updateComplete;

    const strip = el.shadowRoot?.querySelector('.native-summary-strip');
    expect(strip?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      '3 tools · 2 allowed · 1 blocked · 0 with rules · asks a human by default'
    );

    // The counts filter the list, as they do on the MCP strip.
    const blocked = [...(strip?.querySelectorAll('.strip-count') || [])].find(
      (button) => /^\s*1\s+blocked\s*$/.test(button.textContent || '')
    ) as HTMLButtonElement | undefined;
    expect(blocked).to.exist;
    blocked!.click();
    await el.updateComplete;
    expect((el as any).nativeFilters.rules).to.deep.equal(['blocked']);
  });

  it('native summary strip says so when the account default is off', async () => {
    tools = [makeNativeTool()];
    governanceDefaults = {
      native_tool_approvals: 'off',
      approval_workflow_id: null,
    };
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).governanceDefaults !== null,
      'Governance defaults did not load'
    );
    await el.updateComplete;

    expect(
      el.shadowRoot
        ?.querySelector('.native-summary-strip')
        ?.textContent?.replace(/\s+/g, ' ')
        .trim()
    ).to.equal(
      '1 tool · 1 allowed · 0 blocked · 0 with rules · runs without asking by default'
    );
  });

  it('ruleless native rows claim no effect while governance defaults are unread', async () => {
    holdGovernanceGet = new Promise((resolve) => {
      releaseHeldGovernance = resolve;
    });
    tools = [makeNativeTool()];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).tools?.length === 1,
      'Tools did not load'
    );
    await el.updateComplete;

    expect((el as any).governanceDefaults).to.equal(null);
    expect((el as any)._nativeAsksByDefault()).to.equal(null);
    expect(await nativeNoRulesText(el)).to.equal('No rules');
    expect(await nativeNoRulesText(el)).to.not.include('allowed');
    expect(await nativeNoRulesText(el)).to.not.include('asks a human');

    releaseHeldGovernance!(
      new Response(
        JSON.stringify({
          defaults: governanceDefaults,
          override_agent_ids: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      )
    );
    releaseHeldGovernance = null;
    holdGovernanceGet = null;
    await waitUntil(
      () => (el as any).governanceDefaults !== null,
      'Governance defaults did not load after release'
    );
    await el.updateComplete;
    expect(await nativeNoRulesText(el)).to.equal(
      'No rules · asks a human (account default)'
    );
  });

  it('ruleless native rows do not claim allowed when governance defaults fail to load', async () => {
    failGovernanceGet = true;
    tools = [makeNativeTool()];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => !(el as any).loading && (el as any).governanceLoadFailed,
      'Governance load failure was not recorded'
    );
    await el.updateComplete;

    expect((el as any)._nativeAsksByDefault()).to.equal(null);
    expect(
      el.shadowRoot?.querySelector('#native-approvals-defaults-card')
        ?.textContent
    ).to.include('Could not load this setting');
    expect(await nativeNoRulesText(el)).to.equal('No rules');
    expect(await nativeNoRulesText(el)).to.not.include('allowed');
    expect(await nativeNoRulesText(el)).to.not.include('asks a human');
  });

  it('blocked switch sends is_enabled=false', async () => {
    tools = [
      makeTool(),
      makeNativeTool({
        config_id: 'cfg-native',
        is_enabled: true,
      }),
    ];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 2,
      'Tools did not load'
    );
    await el.updateComplete;

    const nativeEditor = el.shadowRoot?.querySelector(
      'sl-tab-panel[name="native"] tools-editor-component'
    ) as LitElement;
    const bashItem = [
      ...(nativeEditor.shadowRoot?.querySelectorAll('tool-list-item') || []),
    ].find(
      (item) =>
        (item as LitElement & { tool?: { name: string } }).tool?.name === 'Bash'
    ) as LitElement;
    expect(bashItem).to.exist;
    expect(bashItem.shadowRoot?.querySelector('sl-menu-item')).to.equal(null);

    const blockedSwitch = bashItem.shadowRoot?.querySelector('sl-switch') as
      (HTMLElement & { checked: boolean }) | null;
    expect(blockedSwitch).to.exist;
    // B-T1: the switch is labelled with the verb, not with a state that read
    // as "this tool is blocked" beside an off switch.
    expect(
      blockedSwitch!.querySelector('.switch-label')?.textContent?.trim()
    ).to.equal('Block');
    expect(blockedSwitch!.checked).to.equal(false);

    blockedSwitch!.checked = true;
    blockedSwitch!.dispatchEvent(
      new CustomEvent('sl-change', { bubbles: true })
    );

    await waitUntil(() => {
      return fetchStub.getCalls().some((call) => {
        const url = String(call.args[0]);
        const method = String(
          (call.args[1] as RequestInit | undefined)?.method || 'GET'
        ).toUpperCase();
        return (
          url.includes('/api/v1/tool-configurations/cfg-native') &&
          method === 'PUT'
        );
      });
    }, 'Blocked switch did not update the configuration');

    const updateCall = fetchStub.getCalls().find((call) => {
      const url = String(call.args[0]);
      const method = String(
        (call.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return (
        url.includes('/api/v1/tool-configurations/cfg-native') &&
        method === 'PUT'
      );
    });
    const body = JSON.parse(
      String((updateCall?.args[1] as RequestInit | undefined)?.body || '{}')
    );
    expect(body.is_enabled).to.equal(false);
  });

  it('blocked switch on a native tool without config_id creates an agent config', async () => {
    tools = [makeTool(), makeNativeTool({ is_enabled: true })];
    window.history.replaceState(
      {},
      '',
      `${window.location.pathname}?tab=native`
    );

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(
      () => (el as any).tools?.length === 2,
      'Tools did not load'
    );
    await el.updateComplete;

    const nativeEditor = el.shadowRoot?.querySelector(
      'sl-tab-panel[name="native"] tools-editor-component'
    ) as LitElement;
    const bashItem = [
      ...(nativeEditor.shadowRoot?.querySelectorAll('tool-list-item') || []),
    ].find(
      (item) =>
        (item as LitElement & { tool?: { name: string } }).tool?.name === 'Bash'
    ) as LitElement;
    expect(bashItem).to.exist;

    const blockedSwitch = bashItem.shadowRoot?.querySelector('sl-switch') as
      (HTMLElement & { checked: boolean }) | null;
    expect(blockedSwitch).to.exist;
    blockedSwitch!.checked = true;
    blockedSwitch!.dispatchEvent(
      new CustomEvent('sl-change', { bubbles: true })
    );

    await waitUntil(() => {
      return fetchStub.getCalls().some((call) => {
        const url = String(call.args[0]);
        const method = String(
          (call.args[1] as RequestInit | undefined)?.method || 'GET'
        ).toUpperCase();
        return url.endsWith('/api/v1/tool-configurations') && method === 'POST';
      });
    }, 'Blocked switch did not create a configuration');

    const createCall = fetchStub.getCalls().find((call) => {
      const url = String(call.args[0]);
      const method = String(
        (call.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return url.endsWith('/api/v1/tool-configurations') && method === 'POST';
    });
    const body = JSON.parse(
      String((createCall?.args[1] as RequestInit | undefined)?.body || '{}')
    );
    expect(body.tool_source).to.equal('agent');
    expect(body.mcp_server_id).to.equal(null);
    expect(body.tool_name).to.equal('Bash');
    expect(body.is_enabled).to.equal(false);
  });
});

describe('ToolsView – suggested rules', () => {
  let fetchStub: sinon.SinonStub;
  let initialUrl: string;
  let servers: any[];
  let tools: any[];
  let aiModels: any[];
  let mcpDefault: string | null;
  let failSave: boolean;
  let generatedYaml: string;
  let generatedDiff: any;

  beforeEach(() => {
    initialUrl = location.href;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    servers = [];
    mcpDefault = 'allow';
    failSave = false;
    tools = [];
    aiModels = [
      {
        id: 'model-1',
        name: 'Default Model',
        provider_name: 'openai',
        model_identifier: 'gpt-test',
        is_default: true,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ];
    generatedYaml = 'version: "1.0"\nmetadata:\n  name: starter-policy';
    generatedDiff = {
      has_changes: true,
      summary: '2 change(s) detected',
      changes: [
        {
          path: '$.tools.github_search_issues',
          operation: 'modify',
          old_value: { action: 'require_approval' },
          new_value: { action: 'allow' },
        },
        {
          path: '$.approval_workflows.github-approval',
          operation: 'add',
          new_value: { type: 'human' },
        },
      ],
    };

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (
          (url.endsWith('/api/v1/tools') ||
            url.endsWith('/api/v1/tools/summary')) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify(tools), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/tool-sets') && method === 'GET') {
          return new Response('[]');
        }
        if (url.endsWith('/api/v1/mcp-servers') && method === 'GET') {
          return new Response(JSON.stringify(servers), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (
          url.endsWith('/api/v1/approval-routes?include_generated=false') &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/features') && method === 'GET') {
          return new Response(JSON.stringify({ features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/auth/users/me') && method === 'GET') {
          return new Response(JSON.stringify({ id: 'user-1' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/ai-models') && method === 'GET') {
          return new Response(JSON.stringify(aiModels), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/policies/generate') && method === 'POST') {
          return new Response(
            JSON.stringify({
              yaml: generatedYaml,
              warnings: ['Review mutating tools before applying.'],
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }
        if (url.endsWith('/account/governance-defaults')) {
          return new Response(
            JSON.stringify({
              defaults: {},
              mcp_default: mcpDefault,
              override_agent_ids: [],
            })
          );
        }
        if (url.endsWith('/rule-suggestions/save')) {
          if (failSave) return new Response('{}', { status: 503 });
          const saved = JSON.parse(String(init?.body)).rules;
          for (const rule of saved) {
            const tool = tools.find(
              (t) =>
                t.name === rule.tool && url.includes('/' + t.source_id + '/')
            );
            if (tool) tool.access_rules = [{ ...rule, is_enabled: true }];
          }
          return new Response(
            JSON.stringify({
              results: saved.map((rule: object) => ({
                ...rule,
                status: 'created',
                summary: 'Rule saved.',
              })),
            })
          );
        }
        if (url.includes('/rule-suggestions') && method === 'POST') {
          return new Response(
            JSON.stringify({
              server_id: 'srv-1',
              server_label: 'GitHub MCP',
              has_tools: true,
              origin: 'none',
              rules: [],
              checks: [],
              otherwise_line: 'Everything else: allowed.',
              message: 'No suggestions. You can describe a rule at any time.',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
          return new Response(JSON.stringify(generatedDiff), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
          return new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (
          url.includes('/api/v1/mcp-servers/') &&
          url.endsWith('/scan') &&
          method === 'POST'
        ) {
          return new Response(JSON.stringify({ scanned: true }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${method} ${url}` }),
          {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
    );
  });

  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sessionStorage.clear();
    fetchStub.restore();
    localStorage.clear();
    window.history.replaceState({}, '', initialUrl);
    invalidateApiCaches();
  });

  function makeServer(
    id: string,
    updatedAt: string,
    name = 'GitHub MCP'
  ): Record<string, unknown> {
    return {
      id,
      name,
      url: `https://${id}.example.com/mcp`,
      transport: 'http-streaming',
      auth_type: 'oauth',
      status: 'active',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: updatedAt,
    };
  }

  function makeTool(serverId: string, name = 'github_search_issues') {
    return {
      name,
      description: 'Search issues in GitHub',
      source: 'mcp',
      source_id: serverId,
      source_name: 'GitHub MCP',
      schema: {},
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      access_rules: [],
    };
  }

  const suggestionCalls = () =>
    fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/rule-suggestions'));

  const accessDialog = (el: ToolsView) =>
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="server-access-dialog"]'
    );
  const accessButton = (dialog: HTMLElement, label: string) =>
    [...dialog.querySelectorAll<HTMLElement>('sl-button')].find(
      (button) => button.textContent?.trim() === label
    )!;

  for (const [label, action] of [
    ['Require approval for all', 'require_approval'],
    ['Allow every call', 'allow'],
  ]) {
    it(`saves the explicit "${label}" choice for this server's enabled tools`, async () => {
      servers = [
        { ...makeServer('srv-1', '2026-02-01T00:00:00Z'), auth_type: 'bearer' },
      ];
      tools = [
        makeTool('srv-1', 'read'),
        makeTool('srv-1', 'write'),
        { ...makeTool('srv-1', 'off'), is_enabled: false },
        { ...makeTool('srv-1', 'shadowed'), shadowed: true },
        { ...makeTool('srv-1', 'retired'), missing_tool: true },
        makeTool('another', 'unrelated'),
      ];
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await (el as any)._handleServerAdded(
        new CustomEvent('server-added', { detail: { server: servers[0] } })
      );
      await waitUntil(() =>
        accessDialog(el)?.textContent?.includes('allows every call')
      );
      expect(accessDialog(el)!.textContent).to.contain('2 tools enabled');
      expect(suggestionCalls()).to.be.empty;

      // Closing explicitly leaves the current policy and the row's warning intact.
      accessDialog(el)!.dispatchEvent(new CustomEvent('sl-request-close'));
      await el.updateComplete;
      const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
      const choose = editor.shadowRoot!.querySelector<HTMLElement>(
        '.server-access-action'
      )!;
      expect(choose).to.exist;
      choose.click();
      await waitUntil(() => accessDialog(el));
      failSave = true;
      accessButton(accessDialog(el)!, label).click();
      await waitUntil(() => accessDialog(el)?.querySelector('[role=alert]'));
      expect(accessDialog(el)!.textContent).to.contain('Try again.');
      failSave = false;
      accessButton(accessDialog(el)!, label).click();
      await waitUntil(
        () =>
          !accessDialog(el) &&
          !editor.shadowRoot!.querySelector('.server-access-action')
      );
      const call = suggestionCalls().at(-1)!;
      expect(JSON.parse(String(call.args[1].body)).rules).to.deep.equal([
        { tool: 'read', action },
        { tool: 'write', action },
      ]);
    });
  }

  it('shows the account policy only when known and ignores tool filters for coverage', async () => {
    servers = [
      { ...makeServer('srv-1', '2026-02-01T00:00:00Z'), auth_type: 'bearer' },
    ];
    tools = [
      makeTool('srv-1'),
      { ...makeTool('srv-1', 'write'), approval_workflow_id: 'workflow' },
    ];
    mcpDefault = 'deny';
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => (el as any).mcpDefault === 'deny');
    (el as any).filters = { ...(el as any).filters, query: 'search_issues' };
    await el.updateComplete;
    expect((el as any)._serverAccessMessages()).to.deep.equal({});
    tools.pop();
    await (el as any).loadData();
    expect((el as any)._serverAccessMessages()['srv-1']).to.contain(
      'blocks every call'
    );
    mcpDefault = null;
    invalidateApiCaches('refresh');
    await (el as any)._loadGovernanceDefaults();
    expect((el as any)._serverAccessMessages()['srv-1']).to.contain(
      'could not be confirmed'
    );
  });

  it('offers connection repair instead of rule choices when create saved an error', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        auth_type: 'bearer',
        status: 'error',
        last_error:
          'MCP server rejected authentication or authorization (HTTP 401). Check the API key.',
      },
    ];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    (el as any).oauthAlert = 'success';
    await (el as any)._handleServerAdded(
      new CustomEvent('server-added', { detail: { server: servers[0] } })
    );
    await waitUntil(() => accessDialog(el));
    expect(accessDialog(el)!.textContent).to.contain('HTTP 401');
    expect((el as any).oauthAlert).to.be.null;
    expect(accessButton(accessDialog(el)!, 'Edit connection')).to.exist;
    expect(accessButton(accessDialog(el)!, 'Allow every call')).to.be.undefined;
  });

  it('shows only this scan’s result in the access dialog and clears it on retry', async () => {
    servers = [
      { ...makeServer('srv-1', '2026-02-01T00:00:00Z'), auth_type: 'bearer' },
    ];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await (el as any)._handleServerAdded(
      new CustomEvent('server-added', { detail: { server: servers[0] } })
    );
    await waitUntil(() => accessDialog(el));
    const refresh = accessButton(accessDialog(el)!, 'Refresh tools');
    const scan = fetchStub.withArgs('/api/v1/mcp-servers/srv-1/scan');
    scan.onFirstCall().resolves(
      new Response(JSON.stringify({ detail: 'The server timed out.' }), {
        status: 502,
      })
    );
    refresh.click();
    await waitUntil(() =>
      accessDialog(el)
        ?.querySelector('[role=alert]')
        ?.textContent?.includes('The server timed out.')
    );

    let finish!: (response: Response) => void;
    scan.onSecondCall().returns(
      new Promise<Response>((resolve) => {
        finish = resolve;
      })
    );
    // A concurrent page refresh can report an unrelated error after the scan.
    const reload = sinon.stub(el as any, 'loadData').callsFake(async () => {
      (el as any).error = 'Approval routes could not be loaded.';
    });
    try {
      refresh.click();
      await waitUntil(() => scan.calledTwice);
      await el.updateComplete;
      expect((el as any).error).to.be.null;
      expect(accessDialog(el)!.querySelector('[role=alert]')).to.be.null;
      finish(new Response('{}'));
      await waitUntil(() => reload.calledOnce && !(el as any).accessSaving);
      expect(accessDialog(el)!.querySelector('[role=alert]')).to.be.null;
    } finally {
      reload.restore();
      finish(new Response('{}'));
    }
  });

  it('sets rules for the reviewed selection from the manual picker', async () => {
    servers = [makeServer('srv-1', '2026-02-01T00:00:00Z')];
    tools = [
      'read_record',
      'update_record',
      'update_label',
      'update_total',
    ].map((name) => makeTool('srv-1', name));
    const blanket = {
      id: 'existing',
      action: 'allow',
      is_enabled: true,
      condition_expression: null,
    };
    tools[1].access_rules = [blanket];
    tools[3].access_rules = [
      { ...blanket, condition_expression: 'args.amount > 0' },
    ];
    tools[0].free_form_code = true;
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading);
    el.shadowRoot!.querySelector('tools-editor-component')!.dispatchEvent(
      new CustomEvent('suggest-rules', { detail: 'srv-1' })
    );
    await el.updateComplete;
    el.shadowRoot!.querySelector<HTMLElement>('[slot="pick-tools"]')!.click();
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector(
      'sl-dialog[label^="Set rules"]'
    )!;
    expect(dialog.textContent?.toLowerCase()).to.contain(
      'rules cannot reliably distinguish reads from writes'
    );
    const filter = dialog.querySelector('sl-input') as any;
    filter.value = 'update';
    filter.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    const all = dialog.querySelector('sl-checkbox') as any;
    all.checked = true;
    all.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(dialog.querySelector('p[role="status"]')!.textContent).to.contain(
      '1 to add · 1 to change · 0 already set'
    );
    expect(dialog.querySelectorAll('li sl-checkbox[disabled]')).to.have.length(
      1
    );
    (dialog.querySelector('sl-button[variant=primary]') as HTMLElement).click();
    await waitUntil(() =>
      suggestionCalls().some((call) => String(call.args[0]).endsWith('/save'))
    );
    const call = suggestionCalls().find((call) =>
      String(call.args[0]).endsWith('/save')
    )!;
    expect(
      JSON.parse(String((call.args[1] as RequestInit).body)).expected_rules
    ).to.deep.equal({
      update_label: null,
      update_record: { id: 'existing', action: 'allow' },
    });
    expect(
      JSON.parse(String((call.args[1] as RequestInit).body))
        .rules.map((r: any) => r.tool)
        .sort()
    ).to.deep.equal(['update_label', 'update_record']);
  });

  it('opens the suggested rules from a server row and waits longer', async () => {
    servers = [makeServer('srv-1', '2026-02-01T00:00:00Z')];
    tools = [makeTool('srv-1')];
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Initial load did not finish');
    await el.updateComplete;

    const editor = el.shadowRoot!.querySelector(
      'tools-editor-component'
    ) as HTMLElement;
    editor.dispatchEvent(new CustomEvent('suggest-rules', { detail: 'srv-1' }));
    await el.updateComplete;

    expect((el as any).suggestRulesFor.server.id).to.equal('srv-1');
    const block = el.shadowRoot!.querySelector('server-rule-suggestions')!;
    expect(block.getAttribute('wait-seconds')).to.equal('45');
    await waitUntil(
      () => suggestionCalls().length > 0,
      'no suggestion request'
    );
    const body = JSON.parse(
      String((suggestionCalls()[0].args[1] as RequestInit).body)
    );
    expect(body.wait_seconds).to.equal(45);
  });

  const member = {
    id: 'user-1',
    person_id: 'person-1',
    account_id: 'account-1',
    permissions: ['manage_tools', 'manage_policies'],
  };

  function setMember(
    account = member.account_id,
    id = member.id,
    sid?: string
  ): void {
    const claims = btoa(JSON.stringify({ sub: id, account_id: account, sid }));
    localStorage.setItem('accessToken', 'fixture.' + claims + '.local');
  }

  function publishSession(scope = 'test', accessRevision = 'initial'): void {
    setConsoleSession({
      enabled: false,
      permissions: member.permissions,
      cache: new ConsoleReadCache({
        person: member.person_id,
        effectivePerson: member.id,
        account: member.account_id,
        scope,
        accessRevision,
      }),
    });
  }

  function startReturn(location = '#setup_mcp=success'): void {
    servers[0].account_id = member.account_id;
    setNewConsoleForTest(false);
    setMember();
    publishSession();
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () => Response.json(member));
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: true, assignments: [] })
      );
    rememberRuleSuggestions('srv-1');
    history.replaceState({}, '', '/console/tools' + location);
  }

  describe('scoped OAuth return', () => {
    beforeEach(() => {
      servers = [
        {
          ...makeServer('srv-1', '2026-02-01T00:00:00Z', 'Records'),
          connection_state: 'connected',
          connection_mode: 'shared',
          last_scan_at: '2026-02-01T00:00:00Z',
        },
      ];
      tools = [
        { ...makeTool('srv-1', 'list_items'), read_only_hint: true },
        { ...makeTool('srv-1', 'edit_item'), read_only_hint: false },
        makeTool('srv-1', 'archive_item'),
      ];
    });

    afterEach(() => {
      settleConsoleSession();
      expect(
        fetchStub
          .getCalls()
          .filter(
            ({ args: [input, init] }) =>
              (init?.method ??
                (input instanceof Request ? input.method : 'GET')) !== 'GET'
          )
          .map(({ args }) => String(args[0]))
      ).to.deep.equal([]);
    });

    async function loaded(): Promise<ToolsView> {
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      // Session disposal retires the load before its context can resolve.
      await waitUntil(
        () =>
          !(el as any).toolsContextLoading ||
          (!(el as any).loading && !(el as any).hasLoadedTools)
      );
      await el.updateComplete;
      return el;
    }

    for (const cold of [false, true]) {
      it(`offers the exact split once on a ${cold ? 'cold' : 'warm'} successful return`, async () => {
        startReturn();
        if (cold) {
          setConsoleSession(null);
          resetConsolePreferencesForTest();
          beginConsoleSession();
        }
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        if (cold) {
          expect(accessDialog(el)).to.be.null;
          setNewConsoleForTest(false);
          publishSession();
          settleConsoleSession();
        }
        await waitUntil(() => !(el as any).toolsContextLoading);
        await el.updateComplete;
        const dialog = accessDialog(el);
        expect(dialog).to.exist;
        expect(dialog!.getAttribute('label')).to.equal('Tool access · Records');
        expect(dialog!.textContent).to.contain('Run without approval (1)');
        expect(dialog!.textContent).to.contain('Need approval (2)');
        expect(location.hash).to.equal('');
        expect(pendingRuleSuggestions()).to.be.null;
        for (const path of [
          'mcp-servers',
          'tools/summary',
          'approval-routes?include_generated=false',
        ]) {
          expect(
            fetchStub.withArgs('/api/v1/' + path).firstCall.args[1].cache
          ).to.equal('no-store');
        }
        dialog!.dispatchEvent(new CustomEvent('sl-request-close'));
        await (el as any).loadData();
        await el.updateComplete;
        expect(accessDialog(el)).to.be.null;
        el.remove();
        history.replaceState({}, '', '/console/tools#setup_mcp=success');
        expect(Boolean(accessDialog(await loaded()))).to.be.false;
      });
    }

    it('keeps discovery separate from the personal connection', async () => {
      startReturn('#setup_mcp=discovery&server=srv-1');
      Object.assign(servers[0], {
        connection_mode: 'per_member',
        member_connection_state: 'disconnected',
      });
      const el = await loaded();
      expect(accessDialog(el)).to.exist;
      expect((el as any).oauthAlert).to.equal('discovery');
    });

    for (const [resume, callback] of [
      ['discovery:', '#setup_mcp=success'],
      ['personal:srv-1', '?connect=srv-1&result=connected'],
    ]) {
      it(`resumes dedicated setup for ${resume} without a separate offer`, async () => {
        startReturn(callback);
        sessionStorage.setItem('preloop.tools.mcpSetup', resume);
        sessionStorage.setItem(
          'preloop.tools.mcpSetup.scope',
          JSON.stringify(['test', member.id])
        );
        const el = await loaded();
        expect(
          new URLSearchParams(location.search).get('setup_service')
        ).to.equal('srv-1');
        expect(accessDialog(el)).to.be.null;
        expect(pendingRuleSuggestions()).to.be.null;
      });
    }

    it('forgets a server when its sign-in form is abandoned', async () => {
      startReturn('');
      const el = await loaded();
      rememberRuleSuggestions('srv-1');
      await (el as any)._closeServerForm(
        new CustomEvent('close-modal', { detail: { success: false } })
      );
      expect(pendingRuleSuggestions()).to.be.null;
    });

    it('does not use a previous profile if the new read fails', async () => {
      startReturn();
      await getUserProfile();
      fetchStub
        .withArgs('/api/v1/auth/users/me')
        .callsFake(async () => Response.json({}, { status: 403 }));
      expect(Boolean(accessDialog(await loaded()))).to.be.false;
      expect(pendingRuleSuggestions()).to.be.null;
    });

    it('accepts a membership subject without an account claim in the same resolved account', async () => {
      startReturn();
      const claims = btoa(JSON.stringify({ sub: member.id }));
      localStorage.setItem('accessToken', 'fixture.' + claims + '.local');
      rememberRuleSuggestions('srv-1');
      expect(accessDialog(await loaded())).to.exist;
    });

    for (const location of [
      '',
      '#setup_mcp=error',
      '#setup_mcp=unknown',
      '#setup_mcp=discovery',
      '#setup_mcp=success&server=other',
      '#setup_mcp=success&server=srv-1&server=srv-1',
      '#setup_mcp=success&setup_mcp=error',
      '#setup_mcp=success&error=refused',
      '?server=other#setup_mcp=success',
      '?connect=srv-1&result=connected',
      '?assign=srv-1#setup_mcp=success',
      '?connect=srv-1&result=connected#setup_mcp=success',
    ]) {
      it(`retires a mismatched or absent callback ${location || '(no hash)'}`, async () => {
        startReturn(location);
        const el = await loaded();
        expect(accessDialog(el)).to.be.null;
        expect(pendingRuleSuggestions()).to.be.null;
        await (el as any).loadData();
        expect(accessDialog(el)).to.be.null;
      });
    }

    for (const [reason, change] of [
      ['another account', () => setMember('other')],
      [
        'an unreadable session',
        () => localStorage.setItem('accessToken', 'opaque'),
      ],
      [
        'a missing marker',
        () => sessionStorage.removeItem('preloop.pendingRuleSuggestions'),
      ],
      ['another member', () => setMember(member.account_id, 'other')],
      ['another frame scope', () => publishSession('other')],
      [
        'a stale wizard',
        () => sessionStorage.setItem('preloop.tools.mcpSetup.scope', 'other'),
      ],
      [
        'an unscoped marker',
        () => sessionStorage.setItem('preloop.pendingRuleSuggestions', 'srv-1'),
      ],
      [
        'malformed storage',
        () => sessionStorage.setItem('preloop.pendingRuleSuggestions', '{'),
      ],
      ['a different server', () => (servers[0].id = 'other')],
      ['a foreign server', () => (servers[0].account_id = 'other')],
      [
        'a changed authentication type',
        () => (servers[0].auth_type = 'bearer'),
      ],
      ['an inactive server', () => (servers[0].status = 'disabled')],
      ['an unscanned server', () => (servers[0].last_scan_at = null)],
      ['a duplicate server', () => servers.push({ ...servers[0] })],
      ['a read-only server', () => (servers[0].read_only = true)],
      ['a shared row', () => (servers[0].is_shared = true)],
      [
        'a personal connection only',
        () =>
          Object.assign(servers[0], {
            connection_mode: 'per_member',
            member_connection_state: 'connected',
            connection_state: 'disconnected',
          }),
      ],
    ] as const) {
      it(`discards ${reason} without a delayed offer`, async () => {
        startReturn();
        change();
        const el = await loaded();
        expect(accessDialog(el)).to.be.null;
        expect(sessionStorage.getItem('preloop.pendingRuleSuggestions')).to.be
          .null;
      });
    }

    for (const change of [
      { permissions: ['manage_tools'] },
      { permissions: ['manage_policies'] },
      { enroll_only: true },
      { id: 'other' },
      { account_id: 'other' },
      { person_id: 'other' },
    ]) {
      it(`checks fresh authority after ${JSON.stringify(change)}`, async () => {
        startReturn();
        await getUserProfile();
        fetchStub
          .withArgs('/api/v1/auth/users/me')
          .callsFake(async () => Response.json({ ...member, ...change }));
        const el = await loaded();
        expect(fetchStub.withArgs('/api/v1/auth/users/me').callCount).to.equal(
          2
        );
        expect(accessDialog(el)).to.be.null;
        expect(pendingRuleSuggestions()).to.be.null;
      });
    }

    for (const [label, change] of [
      ['token switch', () => setMember('other')],
      ['session disposal', () => setConsoleSession(null)],
      ['new destination', () => history.replaceState({}, '', '?server=other')],
      ['newer return', () => rememberRuleSuggestions('other')],
    ] as const) {
      it(`ignores the inventory after a ${label}`, async () => {
        startReturn();
        fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () => {
          change();
          return Response.json(servers);
        });
        expect(Boolean(accessDialog(await loaded()))).to.be.false;
        expect(pendingRuleSuggestions()).to.equal(
          label === 'newer return' ? 'other' : null
        );
      });
    }

    it('expires the marker after the transaction window', async () => {
      const earlier = Date.now() - 12 * 60_000;
      const now = sinon.stub(Date, 'now').returns(earlier);
      try {
        startReturn();
      } finally {
        now.restore();
      }
      expect(Boolean(accessDialog(await loaded()))).to.be.false;
      expect(pendingRuleSuggestions()).to.be.null;
    });

    it('retains the same subject and account through token renewal', async () => {
      startReturn();
      fetchStub.withArgs('/api/v1/mcp-servers').callsFake(async () => {
        localStorage.setItem(
          'accessToken',
          localStorage.getItem('accessToken') + '2'
        );
        window.dispatchEvent(
          new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
        );
        return Response.json(servers);
      });
      expect(accessDialog(await loaded())).to.exist;
    });
  });

  it('previews and saves the whole custom OAuth inventory from discovery', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z', 'Records'),
        connection_state: 'connected',
      },
    ];
    tools = [
      ...Array.from({ length: 91 }, (_, i) => ({
        ...makeTool('srv-1', 'records_' + i),
        read_only_hint: i < 43 ? true : i < 67 ? false : null,
      })),
      makeTool('srv-1', 'get_unknown'),
      { ...makeTool('srv-1', 'disabled'), is_enabled: false },
      { ...makeTool('srv-1', 'missing'), missing_tool: true },
      { ...makeTool('srv-1', 'shadowed'), shadowed: true },
      makeTool('another', 'unrelated'),
    ];
    startReturn();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => accessDialog(el));
    const dialog = accessDialog(el)!;
    expect(dialog.textContent).to.contain('Server preset · All enabled tools');
    const groups = dialog.querySelectorAll('details');
    expect(groups[0].textContent).to.contain('Run without approval (43)');
    expect(groups[1].textContent).to.contain('Need approval (49)');
    const names = (group: Element): string[] =>
      Array.from(group.querySelectorAll('li strong'), (item) =>
        item.textContent!.trim()
      );
    expect(names(groups[0])).to.have.members(
      tools.slice(0, 43).map((tool) => tool.name)
    );
    expect(names(groups[1])).to.have.members(
      tools.slice(43, 92).map((tool) => tool.name)
    );
    expect(suggestionCalls()).to.be.empty;
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => !accessDialog(el));
    const [save] = suggestionCalls();
    expect(String(save.args[0])).to.include('/srv-1/rule-suggestions/save');
    const body = JSON.parse(String(save.args[1].body));
    expect(body.read_only_preset).to.equal(true);
    expect(body.rules).to.deep.equal(
      tools.slice(0, 92).map(({ name }, i) => ({
        tool: name,
        action: i < 43 ? 'allow' : 'require_approval',
      }))
    );
    expect(body.expected_rules.get_unknown).to.equal(null);
  });

  it('warns about a missing workflow in Tool access even with existing rules', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [
      {
        ...makeTool('srv-1', 'list_records'),
        read_only_hint: true,
        access_rules: [{ id: 'existing', action: 'allow', is_enabled: true }],
      },
      makeTool('srv-1', 'update_record'),
    ];
    startReturn();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => accessDialog(el));
    const dialog = accessDialog(el)!;
    expect(dialog.textContent).to.contain('already has tool rules');
    expect(dialog.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Approval rules block calls until a default approval route is configured.'
    );
    expect(accessButton(dialog, 'Apply preset')).to.exist;
  });

  it('refreshes the server menu preview after a stale hint rejection', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [
      { ...makeTool('srv-1', 'list_records'), read_only_hint: true },
      { ...makeTool('srv-1', 'update_record'), read_only_hint: false },
    ];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).loading);
    el.shadowRoot!.querySelector('tools-editor-component')!.dispatchEvent(
      new CustomEvent('suggest-rules', { detail: 'srv-1' })
    );
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=suggest-rules-dialog]'
    )!;
    expect(dialog.textContent).to.contain('Server preset · All enabled tools');
    const saveUrl = '/api/v1/mcp-servers/srv-1/rule-suggestions/save';
    const save = fetchStub.withArgs(saveUrl);
    save.onFirstCall().callsFake(async () => {
      // Discovery changes between the final client read and the server check.
      tools[0].read_only_hint = undefined;
      return new Response(
        JSON.stringify({ detail: 'The read-only hints changed.' }),
        {
          status: 400,
        }
      );
    });
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(
      () => dialog.querySelector('[role=alert]') && !(el as any).accessSaving
    );
    expect(dialog.textContent).to.contain('read-only hints changed');
    expect(dialog.textContent).to.contain('Need approval (2)');
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => !dialog.hasAttribute('open'));
    expect(
      JSON.parse(String(save.secondCall.args[1].body)).rules
    ).to.deep.equal([
      { tool: 'list_records', action: 'require_approval' },
      { tool: 'update_record', action: 'require_approval' },
    ]);
  });

  it('keeps existing blocks and conditional rules out of a blanket change', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [
      {
        ...makeTool('srv-1', 'list_records'),
        read_only_hint: true,
        access_rules: [{ id: 'block', action: 'deny', is_enabled: true }],
      },
      {
        ...makeTool('srv-1', 'edit_record'),
        access_rules: [
          {
            id: 'limit',
            action: 'allow',
            is_enabled: true,
            condition_expression: 'args.test',
          },
        ],
      },
    ];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).loading);
    el.shadowRoot!.querySelector('tools-editor-component')!.dispatchEvent(
      new CustomEvent('suggest-rules', { detail: 'srv-1' })
    );
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=suggest-rules-dialog]'
    )!;
    expect(dialog.textContent).to.contain('Existing rules to review (2)');
    expect(accessButton(dialog, 'Apply preset')).to.be.undefined;
  });

  it('opens protection for an executor even without a catalog match', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [
      {
        ...makeTool('srv-1', 'edge_execute'),
        upstream_name: 'execute',
        free_form_code: true,
        inspection_profile: 'unsupported',
      },
    ];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).loading);
    el.shadowRoot!.querySelector('tools-editor-component')!.dispatchEvent(
      new CustomEvent('protect-executor', { detail: 'srv-1' })
    );
    await waitUntil(
      () => !!accessDialog(el)?.querySelector('code-rule-presets')
    );
    expect(
      (accessDialog(el)!.querySelector('code-rule-presets') as any).toolName
    ).to.equal('edge_execute');
  });

  it('waits for explicit inspection after a code-mode OAuth return', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [{ ...makeTool('srv-1', 'execute'), free_form_code: true }];
    fetchStub
      .withArgs('/api/v1/mcp-servers/srv-1/catalog-entry')
      .resolves(new Response(JSON.stringify({ code_mode: true })));
    startReturn();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => (el as any).codeModeServerId);
    await el.updateComplete;
    expect(suggestionCalls()).to.be.empty;
    accessButton(accessDialog(el)!, 'Review script inspection').click();
    await waitUntil(() => accessDialog(el)?.querySelector('code-rule-presets'));
    const presets = accessDialog(el)!.querySelector('code-rule-presets') as any;
    expect(presets.toolName).to.equal('execute');
    expect(presets.serverId).to.equal('srv-1');
    expect(accessDialog(el)!.textContent).not.to.contain(
      'Server preset · All enabled tools'
    );
  });

  it('keeps the OAuth choice open, including when there are no suggestions', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'connected',
      },
    ];
    tools = [makeTool('srv-1')];
    startReturn();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() =>
      accessDialog(el)?.textContent?.includes('allows every call')
    );
    expect(pendingRuleSuggestions()).to.equal(null);
    expect(suggestionCalls()).to.be.empty;
    accessButton(accessDialog(el)!, 'Add rules').click();
    const suggestions = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=suggest-rules-dialog]'
    )!;
    await waitUntil(() => suggestionCalls().length > 0);
    expect(suggestions.hasAttribute('open')).to.be.true;
    accessButton(suggestions, 'Choose tools manually').click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('sl-dialog[label^="Set rules on"]')
    );
  });

  it('discards the OAuth return while disconnected and keeps manual re-entry', async () => {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z'),
        connection_state: 'disconnected',
      },
    ];
    startReturn();
    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Initial load did not finish');
    expect((el as any).suggestRulesFor).to.equal(null);
    expect(pendingRuleSuggestions()).to.be.null;
    servers[0].connection_state = 'connected';
    tools = [{ ...makeTool('srv-1'), read_only_hint: true }];
    await (el as any).loadData();
    await el.updateComplete;
    expect(accessDialog(el)).to.be.null;
    await returnToPreset(el);
    expect(suggestionCalls()).to.be.empty;
  });

  it('refresh scans the server and suggests nothing', async () => {
    servers = [makeServer('srv-1', '2026-02-01T00:00:00Z')];
    tools = [makeTool('srv-1')];

    const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
    await waitUntil(() => !(el as any).loading, 'Initial load did not finish');
    await el.updateComplete;

    const editor = el.shadowRoot?.querySelector(
      'tools-editor-component'
    ) as HTMLElement;
    const refresh = editor.shadowRoot?.querySelector(
      'sl-menu-item[data-action="refresh"]'
    ) as HTMLElement | null;
    expect(refresh).to.exist;
    refresh!.click();

    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some(
            (call) =>
              String(call.args[0]).includes('/api/v1/mcp-servers/srv-1/scan') &&
              String(
                (call.args[1] as RequestInit | undefined)?.method || 'GET'
              ).toUpperCase() === 'POST'
          ),
      'Scan request was not made'
    );
    await waitUntil(
      () => !(el as any).loading,
      'Reload after scan did not finish'
    );
    await el.updateComplete;

    expect((el as any).suggestRulesFor).to.equal(null);
    expect(suggestionCalls()).to.have.length(0);
    const generateCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).endsWith('/api/v1/policies/generate')
      );
    expect(generateCall).to.equal(undefined);
  });

  describe('import', () => {
    const uploadCalls = () =>
      fetchStub
        .getCalls()
        .filter(
          (call) =>
            String(call.args[0]).endsWith('/api/v1/policies/upload') &&
            String(
              (call.args[1] as RequestInit | undefined)?.method || 'GET'
            ).toUpperCase() === 'POST'
        );

    function confirmButton(testId: string) {
      return document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector(`[data-testid="${testId}"]`) as
        HTMLElement | undefined;
    }

    async function startImport() {
      const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
      await waitUntil(
        () => !(el as any).loading,
        'Initial load did not finish'
      );
      const file = new File(['version: 1\n'], 'example-policy.yaml', {
        type: 'application/x-yaml',
      });
      const done = (el as any)._importFile(file) as Promise<void>;
      await waitUntil(
        () => !!confirmButton('confirm-dialog-confirm'),
        'no confirm dialog before import'
      );
      return { el, done };
    }

    afterEach(async () => {
      resetConfirmDialogForTests();
      // Shoelace removes each toast itself after the hide animation.
      for (const alert of document.body.querySelectorAll('sl-alert')) {
        await waitUntil(() => alert.open || !alert.isConnected);
        if (alert.isConnected) await alert.hide();
      }
    });

    it('explains the replacement and uploads nothing until confirmed', async () => {
      const { done } = await startImport();

      const dialog = document.querySelector('confirm-dialog')!;
      const text = dialog.shadowRoot?.textContent ?? '';
      expect(text).to.contain('example-policy.yaml');
      expect(text).to.contain('replaces');
      expect(text).to.contain('Rules');
      expect(uploadCalls()).to.have.length(0);

      confirmButton('confirm-dialog-confirm')!.click();
      await done;
      expect(uploadCalls()).to.have.length(1);
      const toast = Array.from(document.querySelectorAll('sl-alert')).find(
        (alert) => alert.textContent?.includes('Imported example-policy.yaml')
      );
      expect(toast, 'expected a success toast').to.exist;
      expect(toast?.getAttribute('variant')).to.equal('success');
    });

    const deleteCalls = (fragment: string) =>
      fetchStub
        .getCalls()
        .filter(
          (call) =>
            String(call.args[0]).includes(fragment) &&
            String(
              (call.args[1] as RequestInit | undefined)?.method || 'GET'
            ).toUpperCase() === 'DELETE'
        );

    it('confirms a rule delete in the console dialog, naming the rule', async () => {
      const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
      await waitUntil(
        () => !(el as any).loading,
        'Initial load did not finish'
      );
      const nativeConfirm = sinon.stub(window, 'confirm').returns(true);
      try {
        const done = (el as any)._handleDeleteRule(
          new CustomEvent('delete-rule', {
            detail: {
              tool: { name: 'list_issues' },
              rule: { id: 'rule-1', action: 'require_approval' },
            },
          })
        ) as Promise<void>;
        await waitUntil(
          () => !!confirmButton('confirm-dialog-confirm'),
          'no confirm dialog'
        );
        expect(nativeConfirm.called).to.equal(false);
        const text =
          document.querySelector('confirm-dialog')?.shadowRoot?.textContent ??
          '';
        expect(text).to.contain('require approval rule on list_issues');
        expect(deleteCalls('/api/v1/access-rules/rule-1')).to.have.length(0);

        confirmButton('confirm-dialog-confirm')!.click();
        await done;
        expect(deleteCalls('/api/v1/access-rules/rule-1')).to.have.length(1);
      } finally {
        nativeConfirm.restore();
      }
    });

    it('confirms a workflow delete and says how many tools use it', async () => {
      tools = [{ ...makeTool('srv-1'), approval_workflow_id: 'wf-1' }];
      const el = (await fixture(html`<tools-view></tools-view>`)) as ToolsView;
      await waitUntil(
        () => !(el as any).loading,
        'Initial load did not finish'
      );
      const nativeConfirm = sinon.stub(window, 'confirm').returns(true);
      try {
        const done = (el as any)._handleDeletePolicy({
          id: 'wf-1',
          name: 'Example workflow',
        }) as Promise<void>;
        await waitUntil(
          () => !!confirmButton('confirm-dialog-confirm'),
          'no confirm dialog'
        );
        expect(nativeConfirm.called).to.equal(false);
        const text =
          document.querySelector('confirm-dialog')?.shadowRoot?.textContent ??
          '';
        expect(text).to.contain('Example workflow');
        expect(text).to.contain('1 tool uses it');

        (
          document
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector(
              'sl-button:not([data-testid])'
            ) as HTMLElement
        ).click();
        await done;
        expect(deleteCalls('/api/v1/approval-routes/wf-1')).to.have.length(0);
      } finally {
        nativeConfirm.restore();
      }
    });

    it('uploads nothing when cancelled and offers the Policies preview', async () => {
      const { done } = await startImport();

      (
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector(
            'sl-button:not([data-testid])'
          ) as HTMLElement
      ).click();
      await done;
      expect(uploadCalls()).to.have.length(0);
      const toast = Array.from(document.querySelectorAll('sl-alert')).find(
        (alert) => alert.querySelector('[data-toast-action]')
      );
      expect(
        toast?.querySelector('[data-toast-action]')?.textContent
      ).to.contain('Preview on Rules');
    });
  });

  function customInventory() {
    servers = [
      {
        ...makeServer('srv-1', '2026-02-01T00:00:00Z', 'Records'),
        auth_type: 'none',
        last_scan_at: '2026-02-01T00:00:00Z',
      },
    ];
    tools = [
      {
        ...makeTool('srv-1', 'update_record'),
        read_only_hint: true,
        access_rules: [
          { id: 'hold', action: 'require_approval', is_enabled: true },
        ],
      },
      { ...makeTool('srv-1', 'list_records'), read_only_hint: false },
      makeTool('srv-1', 'get_unknown'),
    ];
  }

  const presetItem = (el: ToolsView) =>
    el
      .shadowRoot!.querySelector('tools-editor-component')
      ?.shadowRoot!.querySelector<HTMLElement>('[data-action="read-preset"]');

  async function returnToPreset(el: ToolsView) {
    await waitUntil(() => presetItem(el), 'No direct preset action');
    presetItem(el)!.click();
    await waitUntil(() => accessDialog(el)?.querySelector('.read-preset'));
    return accessDialog(el)!;
  }

  for (const enabled of [false, true]) {
    it(`discards a checked preset before the storage signal (new frame ${enabled})`, async () => {
      const initialUrl = location.href;
      history.replaceState(history.state, '', '/console/tools?editor=advanced');
      startTestSession(enabled, 'user-1');
      try {
        customInventory();
        fetchStub
          .withArgs('/api/v1/auth/users/me')
          .callsFake(async () =>
            Response.json({ id: 'user-1', account_id: 'account' })
          );
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        const dialog = await returnToPreset(el);
        let finish!: (response: Response) => void;
        fetchStub
          .withArgs('/api/v1/approval-routes?include_generated=false')
          .returns(new Promise<Response>((resolve) => (finish = resolve)));
        accessButton(dialog, 'Apply preset').click();
        await waitUntil(() => el['checkingPreset']);
        localStorage.setItem('accessToken', 'other');
        finish(Response.json([]));
        await waitUntil(() => !el['checkingPreset']);
        expect(suggestionCalls().length).to.equal(0);
        expect(!!accessDialog(el)).to.be.false;
      } finally {
        history.replaceState(history.state, '', initialUrl);
        endTestSession();
      }
    });
  }
  function reviewedInventory(): void {
    customInventory();
    servers[0].account_id = member.account_id;
    setMember();
    publishSession();
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () => Response.json(member));
    fetchStub
      .withArgs('/api/v1/tool-sets/mine')
      .callsFake(async () =>
        Response.json({ can_manage: true, assignments: [] })
      );
  }

  it('restarts an opening preset read after renewal and ignores the earlier refusal', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !!presetItem(el));
    const list = fetchStub.withArgs(
      '/api/v1/approval-routes?include_generated=false'
    );
    let release!: (response: Response) => void;
    const calls = list.callCount;
    list
      .onCall(calls)
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    presetItem(el)!.click();
    await waitUntil(() => list.callCount > calls);
    renewMember(memberToken(2, member.id, member.account_id));
    await waitUntil(() => !!accessDialog(el)?.querySelector('.read-preset'));
    release(new Response(null, { status: 403 }));
    await el.updateComplete;
    expect(accessDialog(el)?.querySelector('.read-preset')).to.exist;
    expect(suggestionCalls()).to.be.empty;
  });

  for (const enabled of [false, true]) {
    it(`rechecks an interrupted preset with the renewed profile (new frame ${enabled})`, async () => {
      history.replaceState(null, '', '/console/tools?editor=advanced');
      reviewedInventory();
      setNewConsoleForTest(enabled);
      const session = currentConsoleSession()!;
      setConsoleSession({ ...session, enabled });
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const dialog = await returnToPreset(el);
      const me = fetchStub.withArgs('/api/v1/auth/users/me');
      me.onCall(me.callCount).resolves(Response.json({}, { status: 401 }));
      const renew = fetchStub
        .withArgs('/api/v1/auth/refresh')
        .callsFake(async () =>
          Response.json({
            access_token: memberToken(2, member.id, member.account_id),
            refresh_token: 'next',
          })
        );
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(() => !accessDialog(el));
      expect(renew.calledOnce).to.equal(true);
      expect(session.cache.disposed).to.equal(false);
      expect(suggestionCalls()).to.have.length(1);
    });
  }

  it('keeps the open preset across membership renewal', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    renewMember(memberToken(2, member.id, member.account_id));
    await el.updateComplete;
    expect(accessDialog(el) === dialog).to.be.true;
    expect(suggestionCalls()).to.be.empty;
  });

  it('applies the checked preset once after membership renewal during inventory verification', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const list = fetchStub.withArgs('/api/v1/mcp-servers');
    list.onCall(list.callCount).callsFake(async () => {
      renewMember(memberToken(2, member.id, member.account_id));
      return Response.json(servers);
    });
    const apply = accessButton(dialog, 'Apply preset');
    apply.click();
    apply.click();
    await waitUntil(() => !el['checkingPreset']);
    expect(suggestionCalls()).to.have.length(1);
    expect(accessDialog(el)).not.to.exist;
  });

  it('keeps setup and the pending suggestion request on the reviewed server through renewal', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !!presetItem(el));
    const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
    editor.dispatchEvent(new CustomEvent('choose-access', { detail: 'srv-1' }));
    await el.updateComplete;
    const dialog = accessDialog(el)!;
    renewMember(memberToken(2, member.id, member.account_id));
    await el.updateComplete;
    expect(accessDialog(el) === dialog).to.be.true;
    expect(suggestionCalls()).to.be.empty;
    let finish!: (response: Response) => void;
    fetchStub
      .withArgs('/api/v1/mcp-servers/srv-1/rule-suggestions')
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    accessButton(dialog, 'Add rules').click();
    await waitUntil(() => suggestionCalls().length === 1);
    const block = el.shadowRoot!.querySelector('server-rule-suggestions')!;
    renewMember(memberToken(3, member.id, member.account_id));
    await el.updateComplete;
    expect(block.isConnected).to.be.true;
    expect(block.getAttribute('server-id')).to.equal('srv-1');
    finish(
      Response.json({
        server_id: 'srv-1',
        rules: [],
        has_tools: true,
        origin: 'none',
      })
    );
    expect(suggestionCalls()).to.have.length(1);
  });

  for (const change of [
    'ownership',
    'grant revision',
    'prefix',
    'access revision',
    'person',
    'permission',
    'read-only',
  ]) {
    it(
      'retires the preset after a changed ' + change + ' during renewal',
      async () => {
        reviewedInventory();
        servers[0].owner_user_id = member.id;
        servers[0].grant_revision = 'first';
        const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
        const dialog = await returnToPreset(el);
        const apply = accessButton(dialog, 'Apply preset');
        if (change === 'ownership') servers[0].owner_user_id = null;
        if (change === 'prefix') servers[0].tool_prefix = 'later';
        if (change === 'read-only') servers[0].read_only = true;
        if (change === 'grant revision') servers[0].grant_revision = 'changed';
        if (change === 'person' || change === 'permission') {
          fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
            Response.json({
              ...member,
              ...(change === 'person'
                ? { person_id: 'other' }
                : { permissions: ['manage_tools'] }),
            })
          );
        }
        renewMember(memberToken(2, member.id, member.account_id));
        if (change === 'access revision') publishSession('test', 'revised');
        apply.click();
        await waitUntil(() => !accessDialog(el) && !el['checkingPreset']);
        expect(suggestionCalls()).to.be.empty;
      }
    );
  }

  it('finishes a preset save once through renewal and verifies its receipt', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const save = fetchStub.withArgs(
      '/api/v1/mcp-servers/srv-1/rule-suggestions/save'
    );
    save.callsFake(async (_, init) => {
      const { rules } = JSON.parse(init.body);
      renewMember(memberToken(2, member.id, member.account_id));
      for (const rule of rules)
        tools.find((tool) => tool.name === rule.tool).access_rules = [
          { ...rule, is_enabled: true },
        ];
      return Response.json({
        results: rules.map((rule: object) => ({ ...rule, status: 'created' })),
      });
    });
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => !el['checkingPreset']);
    expect(save.callCount).to.equal(1);
    expect(
      fetchStub
        .withArgs('/api/v1/tools/summary')
        .lastCall.calledAfter(save.firstCall)
    ).to.be.true;
    expect(accessDialog(el)).not.to.exist;
  });

  it('does not resubmit a setup choice when its save is refused during renewal', async () => {
    reviewedInventory();
    tools[0].access_rules = [];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !!presetItem(el));
    const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
    editor.dispatchEvent(new CustomEvent('choose-access', { detail: 'srv-1' }));
    await el.updateComplete;
    const save = fetchStub.withArgs(
      '/api/v1/mcp-servers/srv-1/rule-suggestions/save'
    );
    save.callsFake(async () => {
      renewMember(memberToken(2, member.id, member.account_id));
      return new Response('{}', { status: 401 });
    });
    const button = accessButton(accessDialog(el)!, 'Require approval for all');
    button.click();
    button.click();
    await waitUntil(() => !!accessDialog(el)?.querySelector('[role=alert]'));
    expect(save.callCount).to.equal(1);
    expect(fetchStub.withArgs('/api/v1/auth/refresh').called).to.be.false;
  });

  it('blocks a setup handoff while renewed authority is being withdrawn', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !!presetItem(el));
    const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
    editor.dispatchEvent(new CustomEvent('choose-access', { detail: 'srv-1' }));
    await el.updateComplete;
    const add = accessButton(accessDialog(el)!, 'Add rules');
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .callsFake(async () =>
        Response.json({ ...member, permissions: ['manage_tools'] })
      );
    renewMember(memberToken(2, member.id, member.account_id));
    add.click();
    await waitUntil(() => !accessDialog(el));
    expect(el.shadowRoot!.querySelector('server-rule-suggestions')).to.be.null;
    expect(suggestionCalls()).to.be.empty;
  });

  it('discards a checked preset before the storage signal', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    let finish!: (response: Response) => void;
    fetchStub
      .withArgs('/api/v1/approval-routes?include_generated=false')
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => el['checkingPreset']);
    localStorage.setItem('accessToken', 'other');
    finish(Response.json([]));
    await waitUntil(() => !el['checkingPreset']);
    expect(suggestionCalls().length).to.equal(0);
    expect(!!accessDialog(el)).to.be.false;
  });

  it('checks the current workflow and inventory again before applying a preset', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    fetchStub.resetHistory();
    fetchStub
      .withArgs('/api/v1/approval-routes?include_generated=false')
      .callsFake(async () =>
        Response.json([{ id: 'changed', is_default: true }])
      );
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => dialog.querySelector('[role=alert]'));
    expect(suggestionCalls()).to.be.empty;
    for (const path of [
      'tools/summary',
      'mcp-servers',
      'approval-routes?include_generated=false',
    ]) {
      const read = fetchStub
        .getCalls()
        .find(({ args }) => args[0] === '/api/v1/' + path);
      expect(read?.args[1]?.cache, path).to.equal('no-store');
    }
  });

  it('returns to the full custom split without mounting suggestions or writing', async () => {
    customInventory();
    tools[0].in_tool_sets = true;
    tools[1].in_tool_sets = false;
    tools[2].in_tool_sets = false;
    tools.push({ ...makeTool('srv-1', 'unavailable'), is_supported: false });
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => !(el as any).toolsContextLoading);
    (el as any).filters = { ...(el as any).filters, query: 'update_record' };
    await el.updateComplete;
    fetchStub.resetHistory();
    const dialog = await returnToPreset(el);
    const groups = dialog.querySelectorAll('details');
    expect(groups[0].textContent).to.contain('update_record');
    expect(groups[1].textContent).to.contain('Need approval (2)');
    expect(groups[1].textContent).to.contain('list_records');
    expect(groups[1].textContent).to.contain('get_unknown');
    expect(groups[2].textContent).to.contain('Existing rules to replace (1)');
    expect(dialog.textContent).not.to.contain('unavailable');
    expect(el.shadowRoot!.querySelector('server-rule-suggestions')).to.be.null;
    accessButton(dialog, 'Cancel').click();
    await el.updateComplete;
    expect(accessDialog(el)).not.to.exist;
    expect(
      fetchStub
        .getCalls()
        .filter(
          ({ args }) =>
            args[1]?.method === 'POST' || String(args[0]).includes('ai-models')
        )
    ).to.be.empty;
    const second = await returnToPreset(el);
    second.dispatchEvent(new CustomEvent('sl-request-close'));
    await el.updateComplete;
    expect(accessDialog(el)).not.to.exist;
    const editor = el.shadowRoot!.querySelector('tools-editor-component')!;
    expect(
      editor.shadowRoot!.activeElement?.getAttribute('data-server-actions')
    ).to.equal('srv-1');
    expect(suggestionCalls()).to.be.empty;
  });

  it('uses only boolean hints on the server detail page and retries a refused save explicitly', async () => {
    customInventory();
    window.history.replaceState({}, '', '?tab=mcp&server=srv-1');
    tools[0].read_only_hint = 'true';
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    expect(dialog.textContent).to.contain('Run without approval (0)');
    expect(dialog.textContent).to.contain('Need approval (3)');
    failSave = true;
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(
      () => dialog.querySelector('[role=alert]') && !(el as any).accessSaving
    );
    expect(suggestionCalls()).to.have.length(1);
    failSave = false;
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => !accessDialog(el));
    expect(suggestionCalls()).to.have.length(2);
    tools[1].read_only_hint = null;
    await (el as any).loadData();
    await el.updateComplete;
    expect(presetItem(el)).not.to.exist;
  });

  it('hides the preset for shared, unscanned and inactive servers', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const server = servers[0];
    for (const change of [
      { is_shared: true },
      { read_only: true },
      { status: 'error' },
      { last_scan_at: null },
      { auth_type: 'oauth' },
      { auth_type: 'oauth', connection_state: 'connecting' },
    ]) {
      servers = [{ ...server, ...change }];
      await (el as any).loadData();
      await el.updateComplete;
      expect(presetItem(el)).not.to.exist;
    }
    expect(suggestionCalls()).to.be.empty;
  });

  it('checks enabled names and rule identities before one intentional save and readback', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    tools[0].access_rules[0].id = 'replacement';
    tools.push(makeTool('srv-1', 'late_tool'));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(
      () =>
        dialog.querySelector('[role=alert]') &&
        dialog.textContent?.includes('late_tool')
    );
    expect(suggestionCalls()).to.be.empty;
    const apply = accessButton(dialog, 'Apply preset');
    apply.click();
    apply.click();
    await waitUntil(() => !accessDialog(el));
    expect(suggestionCalls()).to.have.length(1);
    const [save] = suggestionCalls();
    expect(JSON.parse(save.args[1].body)).to.deep.equal({
      read_only_preset: true,
      preset_review: Object.fromEntries(
        tools.map((t) => [
          t.name,
          { hint: t.read_only_hint ?? null, choice: 'default' },
        ])
      ),
      expected_rules: {
        update_record: { id: 'replacement', action: 'require_approval' },
        list_records: null,
        get_unknown: null,
        late_tool: null,
      },
      rules: tools.map(({ name }, i) => ({
        tool: name,
        action: i ? 'require_approval' : 'allow',
      })),
    });
    expect(
      fetchStub.withArgs('/api/v1/tools/summary').lastCall.calledAfter(save)
    ).to.be.true;
  });

  it('blocks disabled and multiple rules even when the visible rule allows', async () => {
    customInventory();
    const blanket = { id: 'rule', action: 'allow', is_enabled: true };
    tools[1].access_rules = [{ ...blanket, is_enabled: false }];
    tools[2].access_rules = [blanket, { ...blanket, id: 'another' }];
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    expect(dialog.textContent).to.contain('Existing rules to review (2)');
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
  });

  it('withholds the strict split after losing discovery or direct write authority', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    Object.assign(servers[0], {
      auth_type: 'oauth',
      connection_state: 'disconnected',
      member_connection_state: 'connected',
    });
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(
      () => !dialog.querySelector('.read-preset') && !(el as any).refreshing
    );
    expect(presetItem(el)).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
    servers[0].connection_state = 'connected';
    for (const permissions of [['manage_tools'], ['manage_policies'], []]) {
      invalidateApiCaches();
      fetchStub
        .withArgs('/api/v1/auth/users/me')
        .callsFake(async () => Response.json({ id: 'user-1', permissions }));
      await (el as any).loadData();
      await el.updateComplete;
      expect(presetItem(el)).not.to.exist;
      expect(el.shadowRoot!.querySelector('.read-preset')).not.to.exist;
    }
  });

  for (const change of [
    { id: 'other' },
    { id: 'user-1', account_id: 'other' },
    { id: 'user-1', permissions: ['manage_tools'] },
  ]) {
    it(`discards the open preset after a profile change ${JSON.stringify(change)}`, async () => {
      customInventory();
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const dialog = await returnToPreset(el);
      fetchStub
        .withArgs('/api/v1/auth/users/me')
        .callsFake(async () => Response.json(change));
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(() => !accessDialog(el));
      expect(suggestionCalls()).to.be.empty;
    });
  }

  it('keeps inspection available without requesting suggestions for an annotated discovery', async () => {
    customInventory();
    Object.assign(servers[0], {
      auth_type: 'oauth',
      connection_state: 'connected',
    });
    tools[0].free_form_code = true;
    fetchStub
      .withArgs('/api/v1/mcp-servers/srv-1/catalog-entry')
      .callsFake(async () => Response.json({ code_mode: true }));
    startReturn();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    await waitUntil(() => (el as any).codeModeServerId);
    await el.updateComplete;
    const dialog = accessDialog(el)!;
    expect(dialog.querySelector('.read-preset')).to.exist;
    expect(suggestionCalls()).to.be.empty;
    accessButton(dialog, 'Review script inspection').click();
    await waitUntil(() => dialog.querySelector('code-rule-presets'));
    expect(suggestionCalls()).to.have.length(1);
    expect(JSON.parse(suggestionCalls()[0].args[1].body).code_tool).to.equal(
      'update_record'
    );
  });

  it('allows cancellation and ignores a pending check after the session changes', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    for (const cancel of ['close', 'auth']) {
      const dialog = await returnToPreset(el);
      let finish!: (response: Response) => void;
      fetchStub
        .withArgs('/api/v1/tools/summary')
        .onCall(fetchStub.withArgs('/api/v1/tools/summary').callCount)
        .returns(
          new Promise<Response>((resolve) => {
            finish = resolve;
          })
        );
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(() => (el as any).checkingPreset);
      if (cancel === 'close')
        dialog.dispatchEvent(new CustomEvent('sl-request-close'));
      else window.dispatchEvent(new Event('auth-change'));
      finish(Response.json(tools));
      await waitUntil(() => !(el as any).checkingPreset);
      expect(accessDialog(el)).not.to.exist;
      expect(suggestionCalls()).to.be.empty;
    }
  });

  function holdRead(path: string): {
    started: () => boolean;
    finish: (response: Response) => void;
  } {
    const read = fetchStub.withArgs('/api/v1/' + path);
    const before = read.callCount;
    let finish!: (response: Response) => void;
    read
      .onCall(before)
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    return { started: () => read.callCount > before, finish };
  }

  for (const stage of [
    'opening',
    'check',
    'member state',
    'reload',
    'renewal',
  ]) {
    it(`restores the direct action from fresh inventory after cancelling during ${stage}`, async () => {
      reviewedInventory();
      if (stage === 'member state') servers[0].connection_mode = 'per_member';
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !!presetItem(el));
      if (stage !== 'opening') await returnToPreset(el);
      if (stage === 'reload') {
        const list = fetchStub.withArgs('/api/v1/mcp-servers');
        list
          .onCall(list.callCount)
          .resolves(new Response(null, { status: 503 }));
        accessButton(accessDialog(el)!, 'Apply preset').click();
        await waitUntil(
          () => !!accessButton(accessDialog(el)!, 'Reload tools')
        );
      }
      const loads = sinon.spy(el as any, 'loadData');
      const pending = holdRead(
        stage === 'member state'
          ? 'upstream-connections?server_id=srv-1'
          : stage === 'renewal'
            ? 'auth/users/me'
            : 'approval-routes?include_generated=false'
      );
      if (stage === 'opening') presetItem(el)!.click();
      else {
        if (stage === 'renewal')
          renewMember(memberToken(2, member.id, member.account_id));
        accessButton(
          accessDialog(el)!,
          stage === 'reload' ? 'Reload tools' : 'Apply preset'
        ).click();
      }
      await waitUntil(pending.started);
      const next = holdRead('tools/summary');
      accessButton(accessDialog(el)!, 'Cancel').click();
      await waitUntil(() => !accessDialog(el) && !el['checkingPreset']);
      expect(next.started()).to.be.true;
      expect(!!presetItem(el)).to.be.false;
      for (const path of [
        'auth/users/me',
        'tools/summary',
        'mcp-servers',
        'approval-routes?include_generated=false',
      ]) {
        expect(
          fetchStub.withArgs('/api/v1/' + path).lastCall.args[1].cache,
          path
        ).to.equal('no-store');
      }
      tools.push(makeTool('srv-1', 'fresh_record'));
      next.finish(Response.json(tools));
      await waitUntil(() => !!presetItem(el));
      const dialog = await returnToPreset(el);
      pending.finish(Response.json(stage === 'renewal' ? member : []));
      await loads.firstCall.returnValue;
      await el.updateComplete;
      expect(accessDialog(el) === dialog).to.be.true;
      expect(dialog.textContent).to.contain('fresh_record');
      expect(suggestionCalls()).to.be.empty;
    });
  }

  const failedReads = [
    'approval-routes?include_generated=false',
    'tools/summary',
    'mcp-servers',
    'tool-sets/mine',
  ];
  for (const change of [
    'permission',
    'person',
    'account',
    'grant revision',
    'server',
    'partial inventory',
    'missing server',
    'duplicate server',
    'no hints',
    ...failedReads,
    'profile error',
    'access revision',
    'token before notification',
    'account switch',
  ]) {
    it(`withholds the cancelled preset when rechecking fails (${change})`, async () => {
      reviewedInventory();
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const dialog = await returnToPreset(el);
      const loads = sinon.spy(el as any, 'loadData');
      const pending = holdRead('tools/summary');
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(pending.started);
      const obsolete = Response.json(tools);
      const profile = { ...member };
      if (change === 'permission') profile.permissions = ['manage_tools'];
      if (change === 'person') profile.person_id = 'other';
      if (change === 'account') profile.account_id = 'other';
      if (change === 'grant revision') servers[0].grant_revision = 'later';
      if (change === 'server') servers[0].read_only = true;
      if (change === 'partial inventory')
        servers[0].tool_count = tools.length + 1;
      if (change === 'missing server') servers = [];
      if (change === 'duplicate server') servers.push({ ...servers[0] });
      if (change === 'no hints') tools = [makeTool('srv-1')];
      if (failedReads.includes(change)) {
        const read = fetchStub.withArgs('/api/v1/' + change);
        read
          .onCall(read.callCount)
          .resolves(new Response(null, { status: 503 }));
      }
      const next = holdRead('auth/users/me');
      accessButton(dialog, 'Cancel').click();
      await waitUntil(() => !el['checkingPreset']);
      expect(next.started()).to.be.true;
      if (change === 'access revision') publishSession('test', 'revised');
      if (change === 'token before notification') setMember('other');
      if (change === 'account switch')
        renewMember(memberToken(2, member.id, 'other'));
      next.finish(
        change === 'profile error'
          ? new Response(null, { status: 403 })
          : Response.json(profile)
      );
      await waitUntil(() => !el['refreshing']);
      pending.finish(obsolete);
      await loads.firstCall.returnValue;
      await el.updateComplete;
      expect(!!presetItem(el)).to.be.false;
      expect(!!accessDialog(el)).to.be.false;
      expect(suggestionCalls()).to.be.empty;
    });
  }

  for (const entry of ['choose-access', 'suggest-rules']) {
    it(`keeps an unrelated preset available when cancelling from ${entry}`, async () => {
      reviewedInventory();
      servers.push({ ...servers[0], id: 'srv-2', name: 'Reports' });
      tools.push({
        ...makeTool('srv-2', 'list_reports'),
        read_only_hint: true,
      });
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(() => !!presetItem(el));
      const editor = el.shadowRoot!.querySelector<ToolsEditorComponent>(
        'tools-editor-component'
      )!;
      editor.dispatchEvent(new CustomEvent(entry, { detail: 'srv-1' }));
      await el.updateComplete;
      const dialog =
        accessDialog(el) ??
        el.shadowRoot!.querySelector<HTMLElement>(
          '[data-testid=suggest-rules-dialog]'
        )!;
      const pending = holdRead('approval-routes?include_generated=false');
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(pending.started);
      servers[0].grant_revision = 'later';
      dialog.dispatchEvent(new CustomEvent('sl-request-close'));
      await waitUntil(() => !el['checkingPreset'] && !el['refreshing']);
      pending.finish(Response.json([]));
      await editor.updateComplete;
      expect([...editor.readPresetServers]).to.deep.equal(['srv-2']);
      expect(
        suggestionCalls().some((call) => String(call.args[0]).endsWith('/save'))
      ).to.be.false;
    });
  }

  it('keeps a newer inventory in charge when a preset check is cancelled', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const loads = sinon.spy(el as any, 'loadData');
    const pending = holdRead('approval-routes?include_generated=false');
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(pending.started);
    const latest = holdRead('mcp-servers');
    const refresh = el['loadData']();
    await waitUntil(latest.started);
    const reads = fetchStub.withArgs('/api/v1/mcp-servers').callCount;
    accessButton(dialog, 'Cancel').click();
    await waitUntil(() => !el['checkingPreset']);
    expect(fetchStub.withArgs('/api/v1/mcp-servers').callCount).to.equal(reads);
    latest.finish(Response.json([]));
    await refresh;
    pending.finish(Response.json([]));
    await loads.firstCall.returnValue;
    await el.updateComplete;
    expect(!!presetItem(el)).to.be.false;
    expect(suggestionCalls()).to.be.empty;
  });

  it('restores the direct action after closing a receipt reload without another save', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const list = fetchStub.withArgs('/api/v1/mcp-servers');
    list
      .onCall(list.callCount + 1)
      .resolves(new Response(null, { status: 503 }));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(
      () => !!accessButton(dialog, 'Reload tools') && !el['accessSaving']
    );
    const loads = sinon.spy(el as any, 'loadData');
    const pending = holdRead('mcp-servers');
    accessButton(dialog, 'Reload tools').click();
    await waitUntil(pending.started);
    accessButton(dialog, 'Close').click();
    await waitUntil(() => !!presetItem(el));
    pending.finish(Response.json(servers));
    await loads.firstCall.returnValue;
    await el.updateComplete;
    expect(!!accessDialog(el)).to.be.false;
    expect(suggestionCalls()).to.have.length(1);
  });

  it('keeps a late preset renewal from replacing a newer inventory', async () => {
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const loads = sinon.spy(el as any, 'loadData');
    const check = holdRead('tools/summary');
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(check.started);
    const recovery = holdRead('approval-routes?include_generated=false');
    accessButton(dialog, 'Cancel').click();
    await waitUntil(recovery.started);
    const renewal = holdRead('mcp-servers');
    renewMember(memberToken(2, member.id, member.account_id));
    await waitUntil(renewal.started);
    await el['loadData']();
    await waitUntil(() => !!presetItem(el));
    renewal.finish(Response.json([]));
    recovery.finish(Response.json([]));
    check.finish(Response.json(tools));
    await Promise.all(loads.returnValues);
    await el.updateComplete;
    expect(!!presetItem(el)).to.be.true;
    expect(!!accessDialog(el)).to.be.false;
    expect(suggestionCalls()).to.be.empty;
  });

  for (const permitted of [true, false]) {
    it(`rechecks the cancelled preset on renewal and ignores late success (permitted ${permitted})`, async () => {
      reviewedInventory();
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      const dialog = await returnToPreset(el);
      const loads = sinon.spy(el as any, 'loadData');
      const check = holdRead('approval-routes?include_generated=false');
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(check.started);
      const recovery = holdRead('tools/summary');
      accessButton(dialog, 'Cancel').click();
      await waitUntil(recovery.started);
      const renewed = holdRead('auth/users/me');
      renewMember(memberToken(2, member.id, member.account_id));
      await waitUntil(renewed.started);
      const next = holdRead('tools/summary');
      renewed.finish(
        Response.json(permitted ? member : { ...member, permissions: [] })
      );
      if (permitted) {
        await waitUntil(next.started);
        expect(!!presetItem(el)).to.be.false;
        next.finish(Response.json(tools));
      }
      await waitUntil(() => !el['review']);
      recovery.finish(Response.json(tools));
      check.finish(Response.json([]));
      await Promise.all(loads.returnValues);
      await el.updateComplete;
      expect(next.started()).to.equal(permitted);
      expect(!!presetItem(el)).to.equal(permitted);
      expect(!!accessDialog(el)).to.be.false;
      expect(suggestionCalls()).to.be.empty;
    });
  }

  it('shows a loading status until Classic server details arrive', async () => {
    customInventory();
    Object.assign(servers[0], {
      auth_type: 'oauth',
      connection_state: 'connected',
    });
    const details = holdRead('mcp-servers');
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const status = (): string =>
      el
        .shadowRoot!.querySelector('tools-editor-component')
        ?.shadowRoot?.querySelector('.card-status')
        ?.textContent?.trim() ?? '';
    await waitUntil(() => !!status());
    expect(status()).to.equal('Checking status…');
    details.finish(Response.json(servers));
    await waitUntil(() => status() === 'Connected');
  });

  it('waits for fresh preset authority on return from the new Tools directory', async () => {
    history.replaceState(null, '', '/console/tools');
    reviewedInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const pending = holdRead('tools/summary');
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(pending.started);
    const session = currentConsoleSession()!;
    setConsoleSession({ ...session, enabled: true });
    setNewConsoleForTest(true);
    await waitUntil(() => !!el.shadowRoot!.querySelector('server-inventory'));
    const next = holdRead('auth/users/me');
    setConsoleSession(session);
    setNewConsoleForTest(false);
    await waitUntil(next.started);
    pending.finish(Response.json(tools));
    await waitUntil(() => !el['checkingPreset']);
    expect(!!presetItem(el)).to.be.false;
    next.finish(Response.json(member));
    await waitUntil(() => !!presetItem(el));
    expect(!!accessDialog(el)).to.be.false;
    expect(suggestionCalls()).to.be.empty;
  });

  for (const change of ['none', 'permission', 'login']) {
    it(`rechecks the direct action on same-account return and ignores late initialization (${change})`, async () => {
      reviewedInventory();
      const initial = holdRead('mcp-servers');
      const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
      await waitUntil(initial.started);
      const parent = el.parentElement!;
      el.remove();
      parent.append(el);
      const dialog = await returnToPreset(el);
      const pending = holdRead('tools/summary');
      accessButton(dialog, 'Apply preset').click();
      await waitUntil(pending.started);
      el.remove();
      const next = holdRead('auth/users/me');
      parent.append(el);
      await waitUntil(next.started);
      initial.finish(Response.json([]));
      pending.finish(Response.json(tools));
      await waitUntil(() => !el['checkingPreset']);
      expect(!!presetItem(el)).to.be.false;
      if (change === 'login')
        setMember(member.account_id, member.id, 'replacement');
      next.finish(
        Response.json(
          change === 'permission' ? { ...member, permissions: [] } : member
        )
      );
      await waitUntil(() => !el['refreshing'] && !el['loading']);
      expect(!!presetItem(el)).to.equal(change === 'none');
      expect(!!accessDialog(el)).to.be.false;
      expect(suggestionCalls()).to.be.empty;
    });
  }

  it('requires a new review after a failed server load and a missing target', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const list = fetchStub.withArgs('/api/v1/mcp-servers');
    list.onCall(list.callCount).resolves(new Response('{}', { status: 503 }));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => accessButton(dialog, 'Reload tools'));
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
    accessButton(dialog, 'Reload tools').click();
    await waitUntil(() => accessButton(dialog, 'Apply preset'));
    servers = [];
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => dialog.textContent?.includes('no longer available'));
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
  });

  it('reloads a failed readback without resubmitting the batch', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const list = fetchStub.withArgs('/api/v1/mcp-servers');
    list
      .onCall(list.callCount + 1)
      .resolves(new Response('{}', { status: 503 }));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => accessButton(dialog, 'Reload tools'));
    expect(dialog.textContent).to.contain('Preset saved');
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    accessButton(dialog, 'Reload tools').click();
    await waitUntil(() => !accessDialog(el));
    expect(suggestionCalls()).to.have.length(1);
  });

  it('never retries a preset under another session after a 401', async () => {
    customInventory();
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const save = fetchStub.withArgs(
      '/api/v1/mcp-servers/srv-1/rule-suggestions/save'
    );
    save.onFirstCall().callsFake(async () => {
      localStorage.setItem('accessToken', 'other-session');
      return new Response('{}', { status: 401 });
    });
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => save.called && !(el as any).accessSaving);
    expect(save.callCount).to.equal(1);
  });

  it('rejects a partial inventory and a failed workflow lookup', async () => {
    customInventory();
    servers[0].tool_count = tools.length;
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const dialog = await returnToPreset(el);
    const workflows = fetchStub.withArgs(
      '/api/v1/approval-routes?include_generated=false'
    );
    workflows
      .onCall(workflows.callCount)
      .resolves(new Response('{}', { status: 503 }));
    accessButton(dialog, 'Apply preset').click();
    await waitUntil(() => accessButton(dialog, 'Reload tools'));
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
    tools.pop();
    accessButton(dialog, 'Reload tools').click();
    await waitUntil(() => !(el as any).refreshing);
    await el.updateComplete;
    expect(accessButton(dialog, 'Apply preset')).not.to.exist;
    expect(suggestionCalls()).to.be.empty;
  });
});

describe('ToolsView upstream OAuth lifecycle', () => {
  let fetchStub: sinon.SinonStub;
  let loadStub: sinon.SinonStub;
  const server = {
    id: 'synthetic-oauth',
    name: 'Synthetic OAuth',
    url: 'https://resource.example.com/mcp',
    transport: 'http-streaming',
    auth_type: 'oauth',
    status: 'active',
    created_at: '',
    updated_at: '',
    connection_state: 'disconnected',
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic-session');
    loadStub = sinon
      .stub((customElements.get('tools-view') as any).prototype, 'loadData')
      .resolves();
    fetchStub = sinon
      .stub(window, 'fetch')
      .resolves(
        new Response(
          JSON.stringify({ ...server, connection_state: 'disconnected' }),
          { status: 200 }
        )
      );
    fetchStub
      .withArgs('/api/v1/tool-sets')
      .callsFake(async () => new Response('[]'));
  });
  afterEach(() => {
    fetchStub.restore();
    loadStub.restore();
    localStorage.clear();
  });

  async function view(state: string) {
    const el = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    Object.assign(el, {
      loading: false,
      toolsContextLoading: false,
      toolsSchemasLoading: false,
      currentUser: { id: 'admin', permissions: ['edit_mcp_servers'] },
      mcpServers: [{ ...server, connection_state: state }],
      activeTab: 'mcp',
    });
    await el.updateComplete;
    const editor = el.shadowRoot!.querySelector(
      'tools-editor-component'
    ) as LitElement;
    await editor.updateComplete;
    return { el, editor };
  }

  for (const [state, label] of Object.entries({
    disconnected: 'Disconnected',
    connecting: 'Connecting',
    connected: 'Connected',
    reconnect_required: 'Reconnect required',
  })) {
    it(`renders ${state} with the appropriate connection controls`, async () => {
      const { editor } = await view(state);
      expect(
        editor.shadowRoot!.querySelector(
          '[data-testid="oauth-connection-state"]'
        )?.textContent
      ).to.contain(label);
      const connect = editor.shadowRoot!.querySelector(
        '[data-testid="oauth-connect"]'
      ) as any;
      expect(connect.disabled).to.equal(state === 'connecting');
      expect(
        !!editor.shadowRoot!.querySelector('[data-testid="oauth-disconnect"]')
      ).to.equal(state !== 'disconnected');
    });
  }

  it('checks Classic server status against the same shared revision before disabling', async () => {
    const { el } = await view('connected');
    const saved = {
      ...server,
      connection_mode: 'shared',
      grant_revision: 'reviewed',
    };
    Object.assign(el, { mcpServers: [saved] });
    const path = '/api/v1/mcp-servers/' + server.id;
    const read = fetchStub.withArgs(path);
    read
      .onFirstCall()
      .resolves(Response.json({ ...saved, grant_revision: 'other' }));
    read.onSecondCall().resolves(Response.json(saved));
    const write = fetchStub.withArgs(path + '/reviewed');
    write.resolves(
      Response.json({ ...saved, grant_revision: 'updated', status: 'disabled' })
    );
    const disable = () =>
      el['_handleToggleMCPServer'](
        new CustomEvent('toggle', { detail: { id: server.id, enabled: false } })
      );
    try {
      await disable();
      expect(write.called).to.be.false;
      const change = disable();
      expect(await answerConfirmDialog(true)).to.contain('Disable server');
      await change;
      expect(write.calledOnce).to.be.true;
      expect(JSON.parse(write.firstCall.args[1].body)).to.deep.equal({
        status: 'disabled',
        expected_grant_revision: 'reviewed',
      });
      expect(
        fetchStub.getCalls().filter((call) => call.args[1]?.method === 'PUT')
      ).to.have.length(1);
    } finally {
      resetConfirmDialogForTests();
    }
  });

  it('disconnects through the API and renders the returned state', async () => {
    const { el, editor } = await view('connected');
    (
      editor.shadowRoot!.querySelector(
        '[data-testid="oauth-disconnect"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => (el as any).mcpServers[0].connection_state === 'disconnected'
    );
    const request = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/oauth/disconnect'));
    expect(request).to.exist;
    expect(request!.args[1].method).to.equal('POST');
  });

  it('shows connecting while authorization starts, then surfaces a redacted failure', async () => {
    let finish: (response: Response) => void = () => {};
    fetchStub.callsFake(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        })
    );
    const { el, editor } = await view('disconnected');
    (
      editor.shadowRoot!.querySelector(
        '[data-testid="oauth-connect"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => (el as any).mcpServers[0].connection_state === 'connecting'
    );
    finish(new Response('synthetic-provider-secret', { status: 400 }));
    await waitUntil(() => (el as any).oauthAlert === 'error');
    expect(el.shadowRoot!.textContent).not.to.contain(
      'synthetic-provider-secret'
    );
  });
});
