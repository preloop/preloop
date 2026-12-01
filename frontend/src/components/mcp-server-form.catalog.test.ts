import { html, fixture, expect, waitUntil, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';

import './mcp-server-form';
import { normalizeToolPrefix, type MCPServerForm } from './mcp-server-form';
import { pendingStarterRules } from '../utils/pending-starter-rules';

const STRIPE = {
  id: 'stripe',
  name: 'Stripe',
  description: 'Payments, customers, refunds and payouts.',
  url: 'https://mcp.stripe.com',
  transport: 'http-streaming',
  auth_type: 'oauth',
  suggested_prefix: null,
  prefix_note: 'Stripe tool names already start with stripe_.',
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
        if (url.endsWith('/mcp-servers/catalog')) {
          return new Response(JSON.stringify([STRIPE, TOKEN_SERVER]), {
            status: 200,
          });
        }
        if (url.endsWith('/starter-rules')) {
          return new Response(
            JSON.stringify({
              results: [
                {
                  id: 'refunds-need-approval',
                  label: 'Refunds need approval',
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

  it('fills the form from one click and offers the starter rules', async () => {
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
    const boxes = Array.from(
      root.querySelectorAll('[data-testid="starter-rules"] sl-checkbox')
    ) as any[];
    expect(boxes.map((b) => [b.textContent.trim(), b.checked])).to.deep.equal([
      ['Refunds need approval', true],
      ['Reads run without approval', false],
    ]);
  });

  it('shows only how to connect and the rules; the rest under Advanced', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    const root = el.shadowRoot!;
    const advanced = root.querySelector('sl-details.advanced') as any;
    expect(advanced.open).to.be.false;
    expect(advanced.querySelector('sl-input[name="url"]')).to.exist;
    expect(
      root.querySelector('[data-testid="catalog-connect"]')!.textContent
    ).to.contain('sign in to Stripe');
    expect(root.textContent).to.not.contain('Disconnected');
    const rules = root.querySelector('[data-testid="starter-rules"]')!;
    expect(
      rules.compareDocumentPosition(advanced) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
  });

  it('keeps ticked rules for after the OAuth sign-in', async () => {
    const el = await form();
    pick(el, 'stripe');
    await el.updateComplete;
    await el.handleSave();
    expect(pendingStarterRules()).to.deep.equal({
      'srv-new': ['refunds-need-approval'],
    });
  });

  it('applies ticked rules right after adding a token server', async () => {
    const el = await form();
    pick(el, 'example');
    await el.updateComplete;
    (el as any).bearerToken = 'example-token';
    const added = oneEvent(el, 'server-added');
    await el.handleSave();
    const event = await added;
    const call = requests.find((r) => r.url.endsWith('/starter-rules'))!;
    expect(call.body).to.deep.equal({ rule_ids: ['refunds-need-approval'] });
    expect(event.detail.catalogId).to.equal('example');
    expect(event.detail.starterRules[0].status).to.equal('created');
  });

  it('keeps the ticked rules and says so when they fail to save', async () => {
    fetchStub.restore();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/mcp-servers/catalog')) {
          return new Response(JSON.stringify([STRIPE, TOKEN_SERVER]), {
            status: 200,
          });
        }
        if (url.endsWith('/starter-rules')) {
          return new Response(JSON.stringify({ detail: 'Not allowed' }), {
            status: 403,
          });
        }
        if (url.endsWith('/mcp-servers') && method === 'POST') {
          return new Response(JSON.stringify({ id: 'srv-token' }), {
            status: 200,
          });
        }
        return new Response('{}', { status: 200 });
      });
    const el = await form();
    pick(el, 'example');
    await el.updateComplete;
    (el as any).bearerToken = 'example-token';
    const added = oneEvent(el, 'server-added');
    await el.handleSave();
    const event = await added;
    expect(event.detail.starterRules).to.equal(null);
    expect(event.detail.starterError).to.be.a('string');
    expect(pendingStarterRules()).to.deep.equal({
      'srv-token': ['refunds-need-approval'],
    });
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
    expect(preview).to.contain('added for you');
    expect(preview).to.contain('already start with');

    await el.handleSave();
    const create = requests.find(
      (r) => r.url.endsWith('/mcp-servers') && r.method === 'POST'
    )!;
    expect(create.body.tool_prefix).to.equal('stripe');
  });
});
