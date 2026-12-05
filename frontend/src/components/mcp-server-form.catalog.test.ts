import { html, fixture, expect, waitUntil, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';

import './mcp-server-form';
import { normalizeToolPrefix, type MCPServerForm } from './mcp-server-form';
import { pendingRuleSuggestions } from '../utils/pending-rule-suggestions';

const CURATED = {
  server_id: 'srv-new',
  server_label: 'Example',
  has_tools: true,
  origin: 'catalog',
  origin_line: 'From the Preloop catalog',
  rules: [
    {
      id: 'r1',
      tool: 'stripe_api_write',
      expression: "args.stripe_api_operation_id in ['PostRefunds']",
      action: 'require_approval',
      description: 'Refunds need approval',
      ticked: true,
      sentence:
        'When any agent calls Example stripe_api_write for a refund: ask for approval using Default Approval Workflow.',
    },
    {
      id: 'r2',
      tool: 'stripe_api_read',
      expression: null,
      action: 'allow',
      description: 'Reads run without approval',
      ticked: false,
      sentence:
        'When any agent calls Example stripe_api_read: let it run without approval.',
    },
  ],
  checks: [],
  reads_line: null,
  otherwise_line: 'Everything else runs without approval.',
  workflow: 'Default Approval Workflow',
  message: null,
};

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
};

describe('MCPServerForm catalog', () => {
  let fetchStub: sinon.SinonStub;
  let requests: { url: string; method: string; body: any }[];
  let suggestions: any;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    sessionStorage.clear();
    requests = [];
    suggestions = CURATED;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        requests.push({ url, method, body });
        if (url.endsWith('/mcp-servers/catalog')) {
          return new Response(JSON.stringify([STRIPE, TOKEN_SERVER]), {
            status: 200,
          });
        }
        if (url.endsWith('/rule-suggestions/save')) {
          return new Response(
            JSON.stringify({
              results: [
                {
                  tool: 'stripe_api_write',
                  action: 'require_approval',
                  status: 'created',
                  summary: 'When any agent calls ...',
                },
              ],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/rule-suggestions')) {
          return new Response(JSON.stringify(suggestions), { status: 200 });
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

  async function form(): Promise<MCPServerForm> {
    const el = (await fixture(
      html`<mcp-server-form .opened=${true}></mcp-server-form>`
    )) as MCPServerForm;
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="mcp-catalog"]'),
      'catalog never shown'
    );
    return el;
  }

  function pick(el: MCPServerForm, id: string) {
    (
      el.shadowRoot!.querySelector(`[data-catalog-id="${id}"]`) as HTMLElement
    ).click();
  }

  it('fills the form from one click, without rules before the server exists', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect((root.querySelector('sl-input[name="url"]') as any).value).to.equal(
      'https://mcp.stripe.com'
    );
    expect((root.querySelector('sl-input[name="name"]') as any).value).to.equal(
      'stripe'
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
    expect(advanced.textContent).to.contain('Bearer token (agent API key)');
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

  function block(el: MCPServerForm) {
    return el.shadowRoot!.querySelector('server-rule-suggestions') as any;
  }

  it('offers the suggested rules inside the add dialog and saves the ticked ones with one action', async () => {
    const el = await form();
    const added = oneEvent(el, 'server-added');
    await addTokenServer(el);
    await waitUntil(
      () =>
        block(el)?.shadowRoot?.querySelector(
          '[data-testid="rule-suggestions"]'
        ),
      'suggestions never shown'
    );
    const root = block(el).shadowRoot!;
    expect(el.shadowRoot!.textContent).to.contain('was added');
    expect(root.textContent).to.contain('Suggested rules for Example');
    expect(root.textContent).to.contain('From the Preloop catalog');

    (
      root.querySelector('[data-testid="suggestions-save"]') as HTMLElement
    ).click();
    const event = await added;
    const save = requests.find((r) =>
      r.url.endsWith('/rule-suggestions/save')
    )!;
    expect(save.body.rules.map((r: any) => r.tool)).to.deep.equal([
      'stripe_api_write',
    ]);
    expect(event.detail.savedRules[0].status).to.equal('created');
    expect(event.detail.suggestionNote).to.equal(null);
  });

  it('completes the add flow with a note when nothing is suggested', async () => {
    suggestions = {
      ...CURATED,
      origin: 'none',
      origin_line: null,
      rules: [],
      message: 'No suggestions. You can describe a rule at any time.',
    };
    const el = await form();
    const added = oneEvent(el, 'server-added');
    await addTokenServer(el);
    const event = await added;
    expect(event.detail.savedRules).to.deep.equal([]);
    expect(event.detail.suggestionNote).to.equal(
      'No suggestions. You can describe a rule at any time.'
    );
  });

  it('completes the add flow quietly when the server has no tools yet', async () => {
    suggestions = { ...CURATED, has_tools: false, rules: [], message: null };
    const el = await form();
    const added = oneEvent(el, 'server-added');
    await addTokenServer(el);
    const event = await added;
    expect(event.detail.suggestionNote).to.equal(null);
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
