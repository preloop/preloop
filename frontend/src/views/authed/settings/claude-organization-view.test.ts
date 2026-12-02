import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './claude-organization-view';
import type { ClaudeOrganizationView } from './claude-organization-view';
import type { ClaudeOrgConnection } from '../../../services/claude-org-api';

const ORG = '11111111-2222-4333-8444-555555555555';
const row: ClaudeOrgConnection = {
  id: 'conn-1',
  name: 'Example Team',
  claude_organization_uuid: ORG,
  api_key_id: 'key-1',
  allowed_email_domains: ['example.com'],
  enabled: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  failure_count: 0,
  last_error: null,
  last_error_at: null,
};
const toolSettings = {
  managedMcpServers: {
    preloop: { type: 'http', url: 'https://preloop.example.com/mcp/v1' },
  },
};
const managed = {
  tool_governance_settings: toolSettings,
  managed_settings: {
    ...toolSettings,
    env: { ANTHROPIC_BASE_URL: 'https://preloop.example.com' },
  },
  hooks_block: { hooks: { PreToolUse: [] } },
  notes: ['Seats pick this up on their next start.'],
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('Claude organization settings', () => {
  let rows: (typeof row)[];
  let listStatus: number;
  let posted: unknown;
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    rows = [row];
    listStatus = 200;
    posted = undefined;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        const method = init?.method ?? 'GET';
        if (path.endsWith('/managed-settings')) return json(managed);
        if (method === 'POST') {
          posted = JSON.parse(init!.body as string);
          const created = { ...row, id: 'conn-2', ...(posted as object) };
          return json(created, 201);
        }
        if (method === 'PATCH') {
          const body = JSON.parse(init!.body as string);
          return json({ ...row, ...body });
        }
        if (method === 'DELETE') return new Response(null, { status: 204 });
        if (listStatus !== 200)
          return json({ detail: 'Account admin required' }, listStatus);
        return json(rows);
      });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  const settle = () => new Promise((resolve) => setTimeout(resolve, 30));

  async function view() {
    const el = await fixture<ClaudeOrganizationView>(
      html`<claude-organization-view></claude-organization-view>`
    );
    await waitUntil(
      () =>
        !el.shadowRoot!.textContent!.includes('Loading Claude organizations')
    );
    await settle();
    await el.updateComplete;
    return el;
  }

  it('lists connections and renders the managed settings JSON', async () => {
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-block="managed"]')
    );
    const text = el.shadowRoot!.textContent!;
    expect(text).to.include('Example Team');
    expect(text).to.include(ORG);
    expect(text).to.include('example.com');
    const block = el.shadowRoot!.querySelector('[data-block="managed"]')!;
    expect(block.textContent).to.equal(
      JSON.stringify(managed.managed_settings, null, 2)
    );
    expect(
      el.shadowRoot!.querySelector('[data-block="tool-governance"]')!
        .textContent
    ).to.equal(JSON.stringify(toolSettings, null, 2));
    expect(text).to.include('No routing failures recorded.');
    expect(text).to.include('Seats pick this up on their next start.');
    expect(
      el.shadowRoot!.querySelector('sl-details')!.getAttribute('summary')
    ).to.equal('Optional: approval hooks');
    expect(text).to.include('Preloop credential on each device');
  });

  it('copies either managed settings block', async () => {
    const write = sinon.stub().resolves();
    sinon.stub(navigator, 'clipboard').value({ writeText: write });
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-block="managed"]')
    );
    (
      el.shadowRoot!.querySelector(
        '[data-action="copy-managed"]'
      ) as HTMLElement
    ).click();
    await settle();
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-action="copy-tool-governance"]'
    )!.click();
    await settle();
    expect(write.calledTwice).to.equal(true);
    expect(write.firstCall.args[0]).to.equal(
      JSON.stringify(managed.managed_settings, null, 2)
    );
    expect(write.secondCall.args[0]).to.equal(
      JSON.stringify(toolSettings, null, 2)
    );
  });

  it('shows the latest routing failure and its count', async () => {
    rows = [
      {
        ...row,
        failure_count: 2,
        last_error: 'Requested model is unavailable.',
        last_error_at: '2026-01-02T18:15:00Z',
      },
    ];
    const el = await view();
    const failure = el.shadowRoot!.querySelector('.routing-failure')!;
    expect(failure.textContent).to.match(/2 routing\s+failures/);
    expect(failure.textContent).to.include('Requested model is unavailable.');
    expect(failure.querySelector('time')!.dateTime).to.equal(
      '2026-01-02T18:15:00Z'
    );
  });

  it('posts the connect form', async () => {
    rows = [];
    const el = await view();
    const inputs = el.shadowRoot!.querySelectorAll('sl-input');
    const set = (index: number, value: string) => {
      const input = inputs[index] as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(new Event('sl-input'));
    };
    set(0, 'Example Team');
    set(1, ORG);
    set(2, 'example.com, Example.org');
    await el.updateComplete;
    el.shadowRoot!.querySelector('form')!.dispatchEvent(
      new Event('submit', { cancelable: true })
    );
    await settle();
    await el.updateComplete;
    expect(posted).to.deep.equal({
      name: 'Example Team',
      claude_organization_uuid: ORG,
      allowed_email_domains: ['example.com', 'example.org'],
    });
    expect(el.shadowRoot!.querySelector('[data-connection="conn-2"]')).to.exist;
  });

  it('shows API errors inline on the form', async () => {
    rows = [];
    fetchStub.callsFake(
      async (_input: RequestInfo | URL, init?: RequestInit) =>
        init?.method === 'POST'
          ? json({ detail: 'This organization is already connected.' }, 409)
          : json([])
    );
    const el = await view();
    const inputs = el.shadowRoot!.querySelectorAll('sl-input');
    (inputs[0] as HTMLInputElement).value = 'Example Team';
    inputs[0].dispatchEvent(new Event('sl-input'));
    (inputs[1] as HTMLInputElement).value = ORG;
    inputs[1].dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    el.shadowRoot!.querySelector('form')!.dispatchEvent(
      new Event('submit', { cancelable: true })
    );
    await settle();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.form-error')!.textContent).to.include(
      'already connected'
    );
  });

  it('tells non-admins the page is for account admins only', async () => {
    listStatus = 403;
    const el = await view();
    const denied = el.shadowRoot!.querySelector('[data-state="denied"]');
    expect(denied!.textContent).to.include('account admins');
    expect(el.shadowRoot!.querySelector('form')).to.equal(null);
  });
});
