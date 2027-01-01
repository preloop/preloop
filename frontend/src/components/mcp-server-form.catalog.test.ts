import { resetConfirmDialogForTests } from './confirm-dialog';
import { html, fixture, expect, waitUntil, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';

import './mcp-server-form';
import './connect-server';
import { normalizeToolPrefix, type MCPServerForm } from './mcp-server-form';
import { pendingRuleSuggestions } from '../utils/pending-rule-suggestions';

const STRIPE = {
  id: 'stripe',
  name: 'Stripe',
  description: 'Payments, customers, refunds and payouts.',
  url: 'https://mcp.stripe.com',
  transport: 'http-streaming',
  auth_type: 'oauth',
  suggested_prefix: null,
  prefix_note: 'Stripe tool names already start with stripe_.',
  bearer_auth_note:
    'Use a Stripe agent API key. Stripe MCP stops accepting legacy keys on January 11, 2027.',
  docs_url: 'https://docs.stripe.com/mcp',
  starter_rules: [
    {
      id: 'refunds-need-approval',
      label: 'Refunds need approval',
      tool: 'stripe_api_write',
      action: 'require_approval',
      default: true,
    },
    {
      id: 'reads-allowed',
      label: 'Reads run without approval',
      tool: 'stripe_api_read',
      action: 'allow',
      default: false,
    },
  ],
};

const TOKEN_SERVER = {
  ...STRIPE,
  id: 'example',
  name: 'Example',
  url: 'https://mcp.example.com/mcp',
  auth_type: 'bearer',
  auth_note: 'Paste a token.',
  endpoint_options: {
    'Separate tools': 'https://mcp.example.com/mcp?split_writes=true',
  },
};

describe('MCPServerForm catalog', () => {
  let fetchStub: sinon.SinonStub;
  let requests: { url: string; method: string; body: any }[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    sessionStorage.clear();
    requests = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        requests.push({ url, method, body });
        if (url.endsWith('/mode-change'))
          return Response.json({
            review: 'a'.repeat(64),
            grants: 2,
            assignments: 1,
            pending: 1,
            callers: [
              {
                kind: 'agent',
                principal_id: 'worker',
                name: 'Runner',
                state: 'disconnected',
              },
              {
                kind: 'key',
                principal_id: 'key',
                name: 'Automation',
                state: 'disconnected',
              },
              { kind: 'client', name: 'Editor', state: 'disconnected' },
              { kind: 'member', name: 'Operator', state: 'disconnected' },
            ],
          });
        if (url.endsWith('/mcp-servers/catalog')) {
          return new Response(JSON.stringify([STRIPE, TOKEN_SERVER]), {
            headers: { 'X-Preloop-Agent-Key-Header': '1' },
            status: 200,
          });
        }
        if (url.endsWith('/mcp-servers/reports/reviewed') && method === 'PUT')
          return Response.json({
            id: 'reports',
            grant_revision: 'saved',
            ...body,
            connection_state: 'connected',
          });
        if (
          url.endsWith('/mcp-servers?refuse_internal=true') &&
          method === 'POST'
        ) {
          return new Response(
            JSON.stringify({ id: 'srv-new', grant_revision: 'saved', ...body }),
            {
              status: 200,
            }
          );
        }
        if (url.includes('/oauth/authorize-token')) {
          return new Response('{}', { status: 500 });
        }
        return new Response('{}', { status: 200 });
      });
  });

  afterEach(() => {
    resetConfirmDialogForTests();
    fetchStub.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  for (const mode of ['shared', 'per_member']) {
    it(`warns before switching from ${mode} and supports cancellation and apply`, async () => {
      const el = await fixture<MCPServerForm>(
        html`<mcp-server-form
          .canManageDiscovery=${true}
          .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', grant_revision: 'reviewed', connection_mode: mode }}
        ></mcp-server-form>`
      );
      (el as any).connectionMode = mode === 'shared' ? 'per_member' : 'shared';
      (el as any).bearerToken = 'synthetic';
      for (const action of ['cancel', 'confirm']) {
        const save = el.handleSave();
        await waitUntil(
          () =>
            !!document
              .querySelector('confirm-dialog')
              ?.shadowRoot?.querySelector('sl-dialog[open]')
        );
        const dialog = document.querySelector('confirm-dialog')!.shadowRoot!;
        for (const label of [
          'Operator',
          'Runner',
          'Automation',
          'Editor',
          '2 individual connections',
          '1 assignment',
          '1 pending sign-in',
        ])
          expect(dialog.textContent).to.include(label);
        expect(
          dialog.querySelector('a[href*="agents/worker"]')?.getAttribute('href')
        ).to.include('assign=reports');
        expect(dialog.querySelector('a[href*="api-keys/key"]')).to.exist;
        expect(requests.some((r) => r.method === 'PUT')).to.equal(false);
        dialog
          .querySelector<HTMLElement>(
            action === 'cancel'
              ? 'sl-button.cancel'
              : '[data-testid=confirm-dialog-confirm]'
          )!
          .click();
        await save;
      }
      expect(requests.filter((r) => r.method === 'PUT')).to.have.length(1);
    });
  }

  for (const changed of [true, false]) {
    it(
      'checks caller identities again before a guided save, changed=' + changed,
      async () => {
        const el = await fixture<MCPServerForm>(
          html`<connect-server
            .canManageDiscovery=${true}
            .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', grant_revision: 'reviewed', connection_mode: 'shared' }}
          ></connect-server>`
        );
        const reviewed = sinon.stub().resolves();
        Object.assign(el, {
          connectionMode: 'per_member',
          bearerToken: 'synthetic',
          saveReviewed: reviewed,
        });
        const roster = fetchStub.withArgs(
          '/api/v1/upstream-connections/reports/mode-change'
        );
        const caller = { kind: 'agent', name: 'Runner', state: 'disconnected' };
        const impact = {
          review: 'a'.repeat(64),
          grants: 0,
          assignments: 0,
          pending: 0,
        };
        roster.onFirstCall().resolves(
          Response.json({
            ...impact,
            callers: [
              { ...caller, principal_id: 'one' },
              { ...caller, principal_id: 'two' },
            ],
          })
        );
        roster.onSecondCall().resolves(
          Response.json({
            ...impact,
            callers: [
              { ...caller, principal_id: 'two' },
              { ...caller, principal_id: changed ? 'other' : 'one' },
            ],
          })
        );
        const save = el.handleSave();
        await waitUntil(
          () =>
            !!document
              .querySelector('confirm-dialog')
              ?.shadowRoot?.querySelector('sl-dialog[open]')
        );
        document
          .querySelector('confirm-dialog')!
          .shadowRoot!.querySelector<HTMLElement>(
            '[data-testid=confirm-dialog-confirm]'
          )!
          .click();
        await save;
        expect(roster.callCount).to.equal(2);
        expect(reviewed.callCount).to.equal(changed ? 0 : 1);
        expect(requests.some((r) => r.method === 'PUT')).to.be.false;
      }
    );
  }

  it('keeps the existing mode when the caller list cannot load', async () => {
    fetchStub
      .withArgs('/api/v1/upstream-connections/reports/mode-change')
      .resolves(new Response(null, { status: 503 }));
    const el = await fixture<MCPServerForm>(
      html`<mcp-server-form
        .canManageDiscovery=${true}
        .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', grant_revision: 'reviewed', connection_mode: 'shared' }}
      ></mcp-server-form>`
    );
    (el as any).connectionMode = 'per_member';
    (el as any).bearerToken = 'synthetic';
    await el.handleSave();
    expect((el as any).errorMessage).to.include(
      'Unable to check affected callers'
    );
    expect(requests.some((r) => r.method === 'PUT')).to.be.false;
  });

  it('refuses a confirmed mode switch if management was withdrawn during review', async () => {
    const el = await fixture<MCPServerForm>(
      html`<mcp-server-form
        .canManageDiscovery=${true}
        .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', grant_revision: 'reviewed', connection_mode: 'shared' }}
      ></mcp-server-form>`
    );
    el['connectionMode'] = 'per_member';
    el['bearerToken'] = 'synthetic';
    const save = el.handleSave();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    el.canManageDiscovery = false;
    confirm()!.click();
    await save;
    expect(requests.some((r) => r.method !== 'GET')).to.be.false;
  });

  async function form(): Promise<MCPServerForm> {
    const el = (await fixture(
      html`<mcp-server-form .opened=${true}></mcp-server-form>`
    )) as MCPServerForm;
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-catalog-id="stripe"]'),
      'catalog never shown'
    );
    return el;
  }

  function pick(el: MCPServerForm, id: string) {
    (
      el.shadowRoot!.querySelector(`[data-catalog-id="${id}"]`) as HTMLElement
    ).click();
  }

  it('uses local decorative marks for catalog IDs and exact connected hosts', async () => {
    const el = await form();
    const root = el.shadowRoot!;
    const image = root.querySelector<HTMLImageElement>(
      '[data-catalog-id=stripe] img'
    )!;
    expect(image.getAttribute('src')).to.equal('/images/servers/stripe.svg');
    expect(image.getAttribute('alt')).to.equal('');
    expect(image.width).to.equal(image.height);
    expect(
      root.querySelector('[data-catalog-id=example] .initial')?.textContent
    ).to.equal('E');
    el.existingServers = [
      { name: 'Payments', url: 'https://MCP.STRIPE.COM:443/other?read' },
      { name: 'Stripe', url: 'https://mcp.stripe.com.example.com' },
      { name: 'Stripe', url: 'https://mcp.stripe.com@example.com' },
      { name: 'Stripe', url: 'invalid' },
    ].map((item, index) => ({
      ...item,
      id: String(index),
      status: 'active',
      auth_type: 'none',
      transport: 'http-streaming',
      created_at: '',
      updated_at: '',
    }));
    await el.updateComplete;
    const cards = root.querySelectorAll('a.catalog-card');
    expect(cards[0].querySelector('img')?.src).to.equal(image.src);
    expect(root.querySelectorAll('a.catalog-card img')).to.have.length(1);
    expect(cards[1].querySelector('.initial')?.textContent).to.equal('S');
  });

  it('searches names and descriptions and keeps a custom URL within reach', async () => {
    const el = await form();
    const root = el.shadowRoot!;
    expect(root.querySelector('sl-input[name="url"]')).not.to.exist;
    const search = root.querySelector('sl-input[name="catalog_search"]') as any;
    const first = root.querySelector('[data-catalog-id]')!;
    expect(first.getAttribute('data-catalog-id')).to.equal('custom');
    expect(first.nextElementSibling!.getAttribute('data-catalog-id')).to.equal(
      'rest-api'
    );
    expect(
      first.compareDocumentPosition(search) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.ok;
    search.value = 'refunds';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    expect(root.querySelector('[data-catalog-id="stripe"]')).to.exist;
    search.value = 'no provider matches';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    expect(root.querySelector('[data-catalog-id="stripe"]')).not.to.exist;
    const offer = root.querySelector<HTMLButtonElement>(
      '[role="status"] [data-testid="no-match-custom"]'
    )!;
    expect(offer.textContent).to.contain('Custom server');
    offer.click();
    await el.updateComplete;
    expect(root.querySelector('sl-input[name="url"]')).to.exist;
  });

  it('retains the selected server description and sign-in in Classic', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    const details = el.shadowRoot!.querySelector('.catalog-facts')!.textContent;
    expect(details).to.contain(STRIPE.description);
    expect(details).to.contain('Provider sign-in');
  });

  it('does not offer per-member discovery to a server creator without account management', async () => {
    const el = await form();
    el.canManageDiscovery = false;
    pick(el, 'custom');
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-option[value="per_member"]')).to.be
      .null;
    expect(el.shadowRoot!.querySelector('sl-option[value="shared"]')).to.exist;
  });

  it('shows and saves the agent key header only for per-member OAuth', async () => {
    const el = await form();
    el.canManageDiscovery = true;
    pick(el, 'stripe');
    await el.updateComplete;
    const header = () =>
      el.shadowRoot!.querySelector('sl-input[name="agent_key_header"]');
    expect(header()).not.to.exist;
    const mode = el.shadowRoot!.querySelector(
      'sl-select[name="connection_mode"]'
    )!;
    mode.value = 'per_member';
    mode.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const options = header()!.closest('sl-details');
    expect(options?.summary).to.equal('More options');
    expect(options?.open).to.equal(false);
    expect(header()!.value).to.equal('Authorization');
    header()!.value = 'X-API-Key';
    header()!.dispatchEvent(new Event('sl-input'));
    await el.handleSave();
    expect(
      requests.find(
        (r) => r.method === 'POST' && r.url.includes('/mcp-servers?')
      )?.body.agent_key_header
    ).to.equal('X-API-Key');
  });

  const oauthServer = {
    id: 'reports',
    name: 'Reports',
    url: 'https://example.com',
    auth_type: 'oauth',
    connection_mode: 'per_member',
    agent_key_header: 'X-Example',
    grant_revision: 'reviewed',
    connection_state: 'connected',
    auth_config: { scopes: ['read'], send_identity_headers: false },
  };

  for (const saved of ['Authorization', 'authorization', 'X-Example']) {
    it(`explains dedicated key headers in both forms and reveals a saved override · ${saved}`, async () => {
      const server = { ...oauthServer, agent_key_header: saved };
      const guided = await fixture<MCPServerForm>(
        html`<connect-server
          .canManageDiscovery=${true}
          .server=${server}
        ></connect-server>`
      );
      Object.assign(guided, {
        step: 1,
        impact: { can_manage: true, revision: 'inventory', sets: [] },
      });
      await guided.updateComplete;
      const shared = await edit({ agent_key_header: saved });
      for (const form of [guided, shared]) {
        const field = form.shadowRoot!.querySelector(
          'sl-input[name="agent_key_header"]'
        )!;
        const options = field.closest('sl-details');
        expect(options?.summary).to.equal('More options');
        expect(options?.open).to.equal(saved === 'X-Example');
        expect(field.label).to.equal("Header for agents' own API keys");
        expect(field.helpText).to.include('Members who sign in');
        expect(field.helpText).to.include('provider');
        expect(field.helpText).to.include('Authorization');
        expect(field.maxlength).to.equal(128);
        expect(field.value).to.equal(saved);
      }
      expect(
        guided.shadowRoot!.querySelectorAll(
          'sl-details[summary="More options"]'
        )
      ).to.have.length(1);
      guided
        .shadowRoot!.querySelector<HTMLElement>('footer [variant=primary]')!
        .click();
      await guided.updateComplete;
      expect(guided.shadowRoot!.textContent).to.include(
        saved === 'X-Example'
          ? 'the raw key in X-Example'
          : 'a Bearer token in Authorization'
      );
    });
  }

  for (const result of [
    'saved',
    'other server',
    'older reply',
    'stale revision',
    'refused',
  ]) {
    it(`checks the guided header receipt without starting discovery or replaying a write · ${result}`, async () => {
      const el = await fixture<MCPServerForm>(
        html`<connect-server
          .canManageDiscovery=${true}
          .server=${oauthServer}
        ></connect-server>`
      );
      Object.assign(el, {
        step: 1,
        impact: { can_manage: true, revision: 'inventory', sets: [] },
      });
      await el.updateComplete;
      const field = el.shadowRoot!.querySelector(
        'sl-input[name="agent_key_header"]'
      )!;
      expect(field.value).to.equal('X-Example');
      field.value = 'X-Changed';
      field.dispatchEvent(new Event('sl-input'));
      el.shadowRoot!.querySelector<HTMLElement>(
        'footer [variant=primary]'
      )!.click();
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include('the raw key in X-Changed');
      const update = fetchStub.withArgs(
        '/api/v1/mcp-servers/reports/reviewed?impact_revision=inventory'
      );
      update.callsFake(async () =>
        result === 'refused'
          ? Response.json(
              { detail: { code: 'step_up_required' } },
              { status: 401 }
            )
          : Response.json({
              ...oauthServer,
              id: result === 'other server' ? 'other' : 'reports',
              agent_key_header:
                result === 'older reply' ? undefined : 'X-Changed',
              grant_revision:
                result === 'stale revision'
                  ? oauthServer.grant_revision
                  : 'next',
              connection_state: 'disconnected',
            })
      );
      await el.handleSave();
      expect(update.calledOnce).to.be.true;
      expect(JSON.parse(update.firstCall.args[1].body)).to.include({
        agent_key_header: 'X-Changed',
        expected_grant_revision: 'reviewed',
      });
      expect(requests.every((r) => r.method === 'GET')).to.be.true;
      expect(el['errorMessage'].includes('Refresh')).to.equal(
        result !== 'saved'
      );
      expect(
        !!el.shadowRoot!.querySelector('a[href*="server=reports"]')
      ).to.equal(result === 'saved');
      if (result !== 'refused') {
        await el.handleSave();
        expect(update.calledOnce).to.be.true;
      }
    });
  }

  for (const status of [404, 405, 409]) {
    it(`keeps guided server review after a ${status} without a second write`, async () => {
      const el = await fixture<MCPServerForm>(
        html`<connect-server
          .canManageDiscovery=${true}
          .server=${oauthServer}
        ></connect-server>`
      );
      Object.assign(el, {
        step: 2,
        impact: { can_manage: true, revision: 'inventory', sets: [] },
        agentKeyHeader: 'X-Changed',
      });
      const update = fetchStub.withArgs(
        '/api/v1/mcp-servers/reports/reviewed?impact_revision=inventory'
      );
      update.callsFake(async () => new Response(null, { status }));
      await el.handleSave(true);
      await el.updateComplete;
      const root = el.shadowRoot!;
      expect(root.textContent).to.contain('X-Changed').and.contain('Refresh');
      expect(root.querySelector('footer [variant=primary]')).to.have.property(
        'disabled',
        true
      );
      expect(
        root.querySelector('footer sl-button')!.textContent!.trim()
      ).to.equal('Close');
      await el.handleSave();
      expect(update.calledOnce).to.be.true;
      expect(update.firstCall.args[1]).to.include({
        method: 'PUT',
        redirect: 'error',
      });
      expect(requests.every((r) => r.method === 'GET')).to.be.true;
    });
  }

  for (const missing of ['impact', 'server']) {
    it(`refuses a guided shared edit without the ${missing} revision`, async () => {
      const el = await fixture<MCPServerForm>(
        html`<connect-server
          .server=${{
            ...oauthServer,
            grant_revision: missing === 'server' ? undefined : 'current',
            connection_mode: 'shared',
          }}
        ></connect-server>`
      );
      Object.assign(el, {
        step: 2,
        impact: {
          can_manage: false,
          revision: missing === 'impact' ? undefined : 'inventory',
          sets: [],
        },
      });
      await el.handleSave();
      expect(requests.every((r) => r.method === 'GET')).to.be.true;
      expect(el['errorMessage']).to.include('Refresh');
    });
  }

  it('saves a guided shared connection with edit authority alone', async () => {
    const server = { ...oauthServer, connection_mode: 'shared' };
    const el = await fixture<MCPServerForm>(
      html`<connect-server .server=${server}></connect-server>`
    );
    Object.assign(el, {
      step: 2,
      impact: { can_manage: false, revision: 'inventory', sets: [] },
    });
    const update = fetchStub.withArgs(
      '/api/v1/mcp-servers/reports/reviewed?impact_revision=inventory'
    );
    update.resolves(Response.json(server));
    await el.handleSave();
    expect(update.calledOnce).to.be.true;
    expect(JSON.parse(update.firstCall.args[1].body))
      .to.include({
        connection_mode: 'shared',
        expected_grant_revision: 'reviewed',
      })
      .and.not.have.property('agent_key_header');
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
    expect(el['errorMessage']).to.equal('');
  });

  for (const guided of [false, true]) {
    for (const stale of [false, true]) {
      it(`${stale ? 'rejects a stale' : 'accepts a fresh'} mode receipt without replay in the ${guided ? 'guided' : 'classic'} form`, async () => {
        const server = { ...oauthServer, connection_mode: 'shared' };
        const el = guided
          ? await fixture<MCPServerForm>(
              html`<connect-server
                .canManageDiscovery=${true}
                .server=${server}
              ></connect-server>`
            )
          : await edit(server);
        Object.assign(el, {
          step: 2,
          connectionMode: 'per_member',
          impact: { can_manage: true, revision: 'inventory', sets: [] },
        });
        const update = fetchStub.withArgs(
          '/api/v1/mcp-servers/reports/reviewed' +
            (guided ? '?impact_revision=inventory' : '')
        );
        update.resolves(
          Response.json({
            ...oauthServer,
            grant_revision: stale ? oauthServer.grant_revision : 'next',
          })
        );
        const saved = sinon.spy();
        el.addEventListener(
          guided ? 'inventory-change' : 'server-updated',
          saved
        );
        const saving = el.handleSave();
        await answerConfirmDialog(true);
        await saving;
        expect(JSON.parse(update.firstCall.args[1].body)).to.include({
          expected_grant_revision: 'reviewed',
          expected_connection_review: 'a'.repeat(64),
          connection_mode: 'per_member',
        });
        expect(saved.callCount).to.equal(stale ? 0 : 1);
        if (stale) {
          expect(el['errorMessage']).to.include('Refresh');
          expect(el['connectionMode']).to.equal('per_member');
          await el.handleSave();
        } else {
          expect(el['errorMessage']).to.equal('');
        }
        expect(update.calledOnce).to.be.true;
        expect(requests.every((r) => r.method === 'GET')).to.be.true;
      });
    }
  }

  for (const change of ['method', 'scope', 'destination', 'transport']) {
    it(`requires a new revision for a changed ${change}`, async () => {
      const el = await edit(change === 'method' ? { auth_type: 'bearer' } : {});
      el['authType'] = 'oauth';
      if (change === 'scope') el['oauthScope'] = 'read write';
      if (change === 'destination') el['serverUrl'] = 'https://example.com/new';
      if (change === 'transport') el['transport'] = 'sse';
      const update = fetchStub.withArgs('/api/v1/mcp-servers/reports/reviewed');
      update.callsFake(async (_, init) =>
        Response.json({ ...oauthServer, ...JSON.parse(init.body) })
      );
      const saving = el.handleSave(true);
      await answerConfirmDialog(true);
      await saving;
      expect(el['errorMessage']).to.include('Refresh');
      await el.handleSave();
      expect(update.calledOnce).to.be.true;
      expect(requests.every((r) => r.method === 'GET')).to.be.true;
    });
  }

  it('binds both guided reviews before a deferred switch and retries only sign-in', async () => {
    const el = await fixture<MCPServerForm>(
      html`<connect-server
        .canManageDiscovery=${true}
        .server=${oauthServer}
      ></connect-server>`
    );
    Object.assign(el, {
      step: 2,
      connectionMode: 'shared',
      impact: { can_manage: true, revision: 'inventory', sets: [] },
    });
    const update = fetchStub.withArgs(
      '/api/v1/mcp-servers/reports/reviewed?impact_revision=inventory'
    );
    update.resolves(Response.json(oauthServer));
    const start = fetchStub.withArgs(
      '/api/v1/upstream-connections/reports/shared-authorize-token'
    );
    start.callsFake(async () => new Response(null, { status: 401 }));
    const saving = el.handleSave();
    expect(await answerConfirmDialog(true)).to.include(
      'Other edits are saved before sign-in'
    );
    await saving;
    expect(JSON.parse(update.firstCall.args[1].body)).to.include({
      connection_mode: 'per_member',
      expected_grant_revision: 'reviewed',
      expected_connection_review: 'a'.repeat(64),
    });
    expect(start.calledOnce).to.be.true;
    expect(el['errorMessage']).to.include('Use Sign in');
    el.shadowRoot!.querySelector<HTMLElement>(
      'footer [variant=primary]'
    )!.click();
    await waitUntil(() => start.calledTwice);
    expect(update.calledOnce).to.be.true;
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  it('restarts discovery on the exact existing server without saving it again', async () => {
    const el = await fixture<MCPServerForm>(
      html`<connect-server
        .canManageDiscovery=${true}
        .server=${oauthServer}
      ></connect-server>`
    );
    const start = fetchStub.withArgs(
      '/api/v1/mcp-servers/reports/oauth/authorize-token'
    );
    start.resolves(new Response(null, { status: 401 }));
    const button = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((item) => item.textContent?.includes('Reconnect discovery'))!;
    button.click();
    await waitUntil(() => !!el['errorMessage']);
    expect(start.calledOnce).to.be.true;
    expect(start.firstCall.args[1]).to.include({
      method: 'POST',
      redirect: 'error',
    });
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
    expect(pendingRuleSuggestions()).to.be.null;
  });

  it('keeps an unknown header untouched when an older detail omits it', async () => {
    const server = { ...oauthServer, agent_key_header: undefined };
    const el = await fixture<MCPServerForm>(
      html`<connect-server
        .canManageDiscovery=${true}
        .server=${server}
      ></connect-server>`
    );
    Object.assign(el, {
      step: 1,
      impact: { can_manage: true, revision: 'inventory', sets: [] },
    });
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[name="agent_key_header"]')).to.be
      .null;
    el.shadowRoot!.querySelector<HTMLElement>(
      'footer [variant=primary]'
    )!.click();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).not.to.include(
      'Bearer token in Authorization'
    );
    expect(el.shadowRoot!.textContent).to.include('Header unavailable');
    const update = fetchStub.withArgs(
      '/api/v1/mcp-servers/reports/reviewed?impact_revision=inventory'
    );
    update.resolves(Response.json({ ...server, agent_key_header: 'X-Saved' }));
    await el.handleSave();
    expect(update.calledOnce).to.be.true;
    expect(JSON.parse(update.firstCall.args[1].body)).not.to.have.property(
      'agent_key_header'
    );
  });

  async function edit(overrides: object = {}): Promise<MCPServerForm> {
    return fixture<MCPServerForm>(
      html`<mcp-server-form
        .canManageDiscovery=${true}
        .server=${{ ...oauthServer, ...overrides }}
      ></mcp-server-form>`
    );
  }

  it('resets the header without deleting grants, changing scopes or opening discovery', async () => {
    const el = await edit({ connection_state: 'connecting' });
    expect(el['agentKeyHeader']).to.equal('X-Example');
    expect(el.shadowRoot!.textContent).to.contain('keeps existing sign-ins');
    el['agentKeyHeader'] = '';
    await el.handleSave();
    const writes = requests.filter((r) => r.method !== 'GET');
    expect(writes.map((r) => r.method)).to.deep.equal(['PUT']);
    expect(writes[0].body).to.include({
      agent_key_header: 'Authorization',
      expected_grant_revision: 'reviewed',
    });
    expect(writes[0].body.auth_config).to.deep.equal(oauthServer.auth_config);
    expect(requests.some((r) => r.url.endsWith('/mode-change'))).to.be.false;
  });

  it('keeps the reviewed header draft on an old writer without resubmitting', async () => {
    const el = await edit();
    const update = fetchStub
      .withArgs('/api/v1/mcp-servers/reports/reviewed')
      .resolves(new Response('Do not display this', { status: 404 }));
    el['agentKeyHeader'] = 'X-Changed';
    await el.handleSave(true);
    await el.handleSave();
    expect(update.callCount).to.equal(1);
    expect(update.firstCall.args[1].redirect).to.equal('error');
    expect(el['errorMessage'])
      .to.include('Refresh')
      .and.not.contain('Do not display');
    expect(el.opened).to.be.true;
    expect(el['agentKeyHeader']).to.equal('X-Changed');
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  it('rejects a custom header on create without support from the catalog handler', async () => {
    fetchStub
      .withArgs('/api/v1/mcp-servers/catalog')
      .resolves(Response.json([STRIPE]));
    const el = await form();
    el.canManageDiscovery = true;
    pick(el, 'stripe');
    el['connectionMode'] = 'per_member';
    el['agentKeyHeader'] = 'X-Example';
    await el.handleSave();
    expect(el['errorMessage']).to.include('Update the server');
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  for (const blocked of [
    { grant_revision: undefined },
    { read_only: true },
    { is_shared: true },
  ]) {
    it(`blocks an unsupported or read-only edit (${Object.keys(blocked)[0]})`, async () => {
      const el = await edit(blocked);
      el['agentKeyHeader'] = 'X-Changed';
      await el.handleSave();
      expect(el['errorMessage']).not.to.be.empty;
      expect(requests.every((r) => r.method === 'GET')).to.be.true;
    });
  }

  it('checks caller loss for a same-mode scope edit and cancels on draft changes', async () => {
    const el = await edit();
    el['oauthScope'] = 'read write';
    const saving = el.handleSave();
    await waitUntil(
      () =>
        !!document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    const closed = oneEvent(
      document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelector('sl-dialog')!,
      'sl-after-hide'
    );
    el['agentKeyHeader'] = 'X-Changed';
    expect(await answerConfirmDialog(true)).to.include(
      'Reset individual connections'
    );
    await saving;
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
    await closed;
    const valid = el.handleSave();
    await answerConfirmDialog(true);
    await valid;
    const writes = requests.filter((r) => r.method === 'PUT');
    expect(writes).to.have.length(1);
    expect(writes[0].url).to.equal('/api/v1/mcp-servers/reports/reviewed');
    expect(writes[0].body.expected_connection_review).to.equal('a'.repeat(64));
  });

  it('keeps individual grants until administrator OAuth succeeds and never replays the save', async () => {
    const el = await edit();
    el['connectionMode'] = 'shared';
    el['oauthScope'] = 'read write';
    await el.handleSave();
    expect(el['errorMessage']).to.include('individual mode first');
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
    el['oauthScope'] = 'read';
    const saving = el.handleSave();
    expect(await answerConfirmDialog(true)).to.include(
      'Other edits are saved before sign-in'
    );
    await saving;
    const writes = requests.filter((r) => r.method !== 'GET');
    expect(writes.map((r) => r.method)).to.deep.equal(['PUT', 'POST']);
    expect(writes[0].body).to.include({
      connection_mode: 'per_member',
      expected_connection_review: 'a'.repeat(64),
    });
    expect(writes[1].url).to.match(/reports\/shared-authorize-token$/);
    expect(el['errorMessage']).to.include('Refresh');
  });

  it('does not continue on a mismatched reply or replay a denied update', async () => {
    const el = await edit();
    const response = fetchStub.withArgs('/api/v1/mcp-servers/reports/reviewed');
    response
      .onFirstCall()
      .resolves(
        Response.json({ ...oauthServer, connection_state: 'disconnected' })
      );
    response
      .onSecondCall()
      .resolves(
        Response.json({ detail: { code: 'step_up_required' } }, { status: 401 })
      );
    el['agentKeyHeader'] = 'X-Changed';
    await el.handleSave(true);
    expect(el['errorMessage']).to.include('Refresh');
    await el.handleSave();
    expect(response.callCount).to.equal(1);
    expect(el.opened).to.be.true;
    el.remove();
    const refreshed = await edit();
    refreshed['agentKeyHeader'] = 'X-Changed';
    await refreshed.handleSave();
    expect(response.callCount).to.equal(2);
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
    expect(refreshed.opened).to.be.true;
    expect(refreshed['errorMessage']).to.include('Refresh');
  });

  it('never opens OAuth on an unexpected saved method', async () => {
    const el = await edit();
    fetchStub.withArgs('/api/v1/mcp-servers/reports/reviewed').resolves(
      Response.json({
        ...oauthServer,
        auth_type: 'bearer',
        connection_state: 'disconnected',
      })
    );
    await el.handleSave(true);
    expect(el['errorMessage']).to.include('Refresh');
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  it('retires the form and clears secrets on a changed server binding', async () => {
    const el = await edit();
    el['oauthClientSecret'] = 'discarded';
    el.server = { ...oauthServer, grant_revision: 'other' };
    await el.updateComplete;
    expect(el['oauthClientSecret']).to.equal('');
    expect(el.opened).to.be.false;
    await el.handleSave();
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  it('does not redirect or save again after disposal during a reviewed update', async () => {
    const el = await edit();
    let release!: (response: Response) => void;
    fetchStub
      .withArgs('/api/v1/mcp-servers/reports/reviewed')
      .callsFake(() => new Promise((resolve) => (release = resolve)));
    const saving = el.handleSave(true);
    await waitUntil(() => !!release);
    el.remove();
    release(Response.json(oauthServer));
    await saving;
    expect(requests.every((r) => r.method === 'GET')).to.be.true;
  });

  it('keeps API-key servers on their original raw header and clears a catalog draft', async () => {
    const el = await edit({
      auth_type: 'api_key',
      auth_config: {
        api_key: '***REDACTED***',
        key_name: 'Authorization',
        send_instance_id: false,
      },
    });
    expect(el.shadowRoot!.querySelector('[name="agent_key_header"]')).to.be
      .null;
    el['bearerToken'] = 'synthetic';
    await el.handleSave();
    const body = requests.find((r) => r.method === 'PUT')!.body;
    expect(body).not.to.have.property('agent_key_header');
    expect(body.auth_config).to.deep.equal({
      api_key: 'synthetic',
      key_name: 'Authorization',
      send_instance_id: false,
    });
    const add = await form();
    add.canManageDiscovery = true;
    pick(add, 'stripe');
    add['agentKeyHeader'] = 'X-Changed';
    add['_showCatalog']();
    await add.updateComplete;
    pick(add, 'custom');
    expect(add['agentKeyHeader']).to.equal('Authorization');
  });

  it('saves the selected tool layout and member connection mode together', async () => {
    const el = await form();
    el.canManageDiscovery = true;
    (el as any).existingServers = [
      { name: TOKEN_SERVER.name, url: TOKEN_SERVER.url },
    ];
    pick(el, 'example');
    await el.updateComplete;
    const select = el.shadowRoot!.querySelector(
      'sl-select[label="Tool layout"]'
    )!;
    const mode = el.shadowRoot!.querySelector(
      'sl-select[name="connection_mode"]'
    )!;
    const notice = () => el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(notice()).to.include('Shared with everyone in');
    expect(notice()).not.to.include('Each member connects separately');
    mode.value = 'per_member';
    mode.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(notice()).to.include('Each member connects separately');
    expect(notice()).not.to.include('Shared with everyone in');
    select.value = TOKEN_SERVER.endpoint_options['Separate tools'];
    select.dispatchEvent(new Event('sl-change'));
    (el as any).bearerToken = 'fixture';
    await el.handleSave();
    const saved = requests.find(
      (req) => req.method === 'POST' && req.url.includes('/mcp-servers?')
    );
    expect(saved?.body.url).to.equal(
      TOKEN_SERVER.endpoint_options['Separate tools']
    );
    expect(saved?.body.connection_mode).to.equal('per_member');
    expect(saved?.body.name).to.equal('Example 2');
  });

  it('selects advertised OAuth for a custom URL and preserves a manual choice', async () => {
    const el = await form();
    pick(el, 'custom');
    await el.updateComplete;
    fetchStub
      .withArgs('/api/v1/mcp-servers/probe-auth')
      .callsFake(async () => new Response(JSON.stringify({ oauth: true })));
    const url = el.shadowRoot!.querySelector('sl-input[name="url"]') as any;
    const auth = el.shadowRoot!.querySelector(
      'sl-select[name="auth_type"]'
    ) as any;
    url.value = 'https://mcp.example.com/mcp';
    url.dispatchEvent(new Event('sl-input'));
    url.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => auth.value === 'oauth');
    auth.value = 'bearer';
    auth.dispatchEvent(new Event('sl-change'));
    url.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(auth.value).to.equal('bearer');
  });

  it('discards credentials when changing providers and renders one key input', async () => {
    const el = await form();
    pick(el, 'example');
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelectorAll('sl-input[name="bearer_token"]')
    ).to.have.length(1);
    (el as any).bearerToken = 'synthetic-key';
    (
      el.shadowRoot!.querySelector(
        '[data-testid="change-server"]'
      ) as HTMLElement
    ).click();
    await el.updateComplete;
    pick(el, 'custom');
    await el.updateComplete;
    expect((el as any).bearerToken).to.equal('');
    expect((el as any).serverUrl).to.equal('');
  });

  it('links each active connection and offers another account its own name and prefix', async () => {
    const el = await form();
    const base = {
      url: STRIPE.url,
      status: 'active',
      auth_type: 'oauth',
      connection_state: 'connected',
    };
    (el as any).existingServers = [
      { ...base, id: 'one', name: 'stripe', tool_count: 7 },
      { ...base, id: 'two', name: 'Billing' },
      { ...base, id: 'other', name: 'Shared', is_shared: true },
      {
        ...base,
        id: 'missing',
        name: 'Calendar',
        connection_mode: 'per_member',
        member_connection_state: 'disconnected',
      },
      {
        ...base,
        id: 'personal',
        name: 'Documents',
        connection_mode: 'per_member',
        member_connection_state: 'connected',
        status: 'error',
      },
      { ...base, id: 'offline', name: 'Offline', status: 'error' },
    ];
    await el.updateComplete;
    const panel = el.shadowRoot!.querySelector(
      'sl-tab-panel[name="connected"]'
    )!;
    expect(panel.textContent).to.contain('Active · 7 tools');
    const links = [...panel.querySelectorAll('a')];
    expect(
      links.map((a) => new URL(a.href).searchParams.get('server'))
    ).to.deep.equal(['one', 'two', 'personal']);
    pick(el, 'stripe');
    await el.updateComplete;
    expect((el as any).serverName).to.equal('Stripe 2');
    expect((el as any).toolPrefix).to.equal('stripe_2');
  });

  it('fills the form from one click, without rules before the server exists', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect((root.querySelector('sl-input[name="url"]') as any).value).to.equal(
      'https://mcp.stripe.com'
    );
    expect((root.querySelector('sl-input[name="name"]') as any).value).to.equal(
      'Stripe'
    );
    expect(
      (root.querySelector('sl-select[name="auth_type"]') as any).value
    ).to.equal('oauth');
    expect(
      root.querySelector('.catalog-note a')!.getAttribute('href')
    ).to.equal('https://docs.stripe.com/mcp');
    expect(root.querySelector('sl-checkbox')).to.equal(null);
  });

  it('shows only how to connect; the rest under Advanced', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    const root = el.shadowRoot!;
    const advanced = root.querySelector('sl-details.advanced') as any;
    expect(advanced.open).to.be.false;
    expect(advanced.querySelector('sl-input[name="url"]')).to.exist;
    expect(advanced.textContent).to.contain('API key or token');
    expect(root.querySelector('[data-testid="bearer-auth-note"]')).to.equal(
      null
    );
    expect(
      root.querySelector('[data-testid="catalog-connect"]')!.textContent
    ).to.contain("Stripe's sign-in page");
    expect(root.textContent).to.not.contain('Disconnected');

    // The key cut-off date shows once a bearer token is chosen.
    (el as any).authType = 'bearer';
    await el.updateComplete;
    expect(
      root.querySelector('[data-testid="bearer-auth-note"]')!.textContent
    ).to.contain('January 11, 2027');
  });

  it('offers the suggested rules after the OAuth sign-in', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    await el.handleSave();
    expect(pendingRuleSuggestions()).to.equal('srv-new');
    expect(requests.some((r) => r.url.includes('/rule-suggestions'))).to.be
      .false;
  });

  async function addTokenServer(el: MCPServerForm) {
    pick(el, 'example');
    await el.updateComplete;
    (el as any).bearerToken = 'example-token';
    await el.handleSave();
    await el.updateComplete;
  }

  it('hands the saved server to Tools before making any rule decision', async () => {
    const el = await form();
    const added = oneEvent(el, 'server-added');
    await addTokenServer(el);
    expect((await added).detail.server.id).to.equal('srv-new');
    expect(requests.some((r) => r.url.includes('/rule-suggestions'))).to.be
      .false;
  });

  it('shows the resulting tool name and never doubles the separator', async () => {
    expect(normalizeToolPrefix('stripe_')).to.equal('stripe');
    expect(normalizeToolPrefix('pay__')).to.equal('pay');
    const el = await form();
    pick(el, 'stripe');
    (el as any).toolPrefix = 'stripe_';
    await el.updateComplete;
    const preview = el
      .shadowRoot!.querySelector('[data-testid="prefix-preview"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(preview).to.contain('stripe_stripe_api_write');
    expect(preview).to.not.contain('stripe__');
    expect(preview).to.contain('already start with');

    await el.handleSave();
    const create = requests.find(
      (r) => r.url.includes('/mcp-servers?') && r.method === 'POST'
    )!;
    expect(create.body.tool_prefix).to.equal('stripe');
  });
});
