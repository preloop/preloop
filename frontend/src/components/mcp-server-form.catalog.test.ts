import { html, fixture, expect, waitUntil, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';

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
            status: 200,
          });
        }
        if (url.endsWith('/mcp-servers') && method === 'POST') {
          return new Response(JSON.stringify({ id: 'srv-new', ...body }), {
            status: 200,
          });
        }
        if (url.includes('/oauth/authorize-token')) {
          return new Response('{}', { status: 500 });
        }
        return new Response('{}', { status: 200 });
      });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  for (const mode of ['shared', 'per_member']) {
    it(`warns before switching from ${mode} and supports cancellation and apply`, async () => {
      const el = await fixture<MCPServerForm>(
        html`<mcp-server-form
          .canManageDiscovery=${true}
          .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', connection_mode: mode }}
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
          '1 assignments',
          '1 pending sign-ins',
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
            .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', connection_mode: 'shared' }}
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
        const impact = { grants: 0, assignments: 0, pending: 0 };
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
        .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', connection_mode: 'shared' }}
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
        .server=${{ id: 'reports', name: 'Reports', url: 'https://example.com', auth_type: 'bearer', connection_mode: 'shared' }}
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

  it('searches names and descriptions and keeps a custom URL within reach', async () => {
    const el = await form();
    const root = el.shadowRoot!;
    expect(root.querySelector('sl-input[name="url"]')).not.to.exist;
    const search = root.querySelector('sl-input[name="catalog_search"]') as any;
    search.value = 'refunds';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    expect(root.querySelector('[data-catalog-id="stripe"]')).to.exist;
    search.value = 'no provider matches';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    expect(root.querySelector('[data-catalog-id="stripe"]')).not.to.exist;
    pick(el, 'custom');
    await el.updateComplete;
    expect(root.querySelector('sl-input[name="url"]')).to.exist;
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
      (req) => req.method === 'POST' && req.url.endsWith('/mcp-servers')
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
      (r) => r.url.endsWith('/mcp-servers') && r.method === 'POST'
    )!;
    expect(create.body.tool_prefix).to.equal('stripe');
  });
});
