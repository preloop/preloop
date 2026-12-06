import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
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
  seat_count: 0,
  last_seat_at: null,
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
  let seats: unknown[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    rows = [row];
    listStatus = 200;
    posted = undefined;
    seats = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        const method = init?.method ?? 'GET';
        if (path.endsWith('/managed-settings')) return json(managed);
        if (path.endsWith('/seats')) return json(seats);
        if (path.endsWith('/seat-invitations')) return json([]);
        if (path.endsWith('/features'))
          return json({ features: { rbac: false } });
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
    expect(text).not.to.include('No routing failures recorded.');
    expect(text).to.include('Seats pick this up on their next start.');
    expect(
      el.shadowRoot!.querySelector('[data-hooks]')!.getAttribute('summary')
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

  it('says what a bare upstream error was and that it passed', async () => {
    // protects=an admin can tell a passing overload from a broken setup;
    // fails_when=the failure shows only the upstream's one-word message;
    // no_claim=retry behaviour.
    rows = [
      {
        ...row,
        failure_count: 1,
        last_error: 'Error',
        last_error_at: '2026-01-02T18:15:00Z',
        last_error_status_code: 429,
        last_error_type: 'rate_limit_error',
        last_error_transient: true,
      },
    ];
    const el = await view();
    const failure = el
      .shadowRoot!.querySelector('.routing-failure')!
      .textContent!.replace(/\s+/g, ' ');
    expect(failure).to.include('HTTP 429');
    expect(failure).to.include('rate_limit_error');
    expect(failure).to.include('Upstream message: Error');
    expect(failure).to.include('Transient');
  });

  it('does not call a refusal transient', async () => {
    // protects=a setup fault is never presented as passing; fails_when=a
    // 401 refusal reads as transient; no_claim=none.
    rows = [
      {
        ...row,
        failure_count: 1,
        last_error: 'Different Claude organization',
        last_error_at: '2026-01-02T18:15:00Z',
        last_error_status_code: 401,
        last_error_type: 'org_mismatch',
        last_error_transient: false,
      },
    ];
    const el = await view();
    const failure = el
      .shadowRoot!.querySelector('.routing-failure')!
      .textContent!.replace(/\s+/g, ' ');
    expect(failure).to.include('HTTP 401');
    expect(failure).to.include('Needs action');
    expect(failure).not.to.include('Transient');
    // Preloop's own refusal is not a message from Anthropic.
    expect(failure).to.include('Message: Different Claude organization');
    expect(failure).not.to.include('Upstream message');
  });

  it('offers tools-only first and warns before the routing block', async () => {
    // protects=an admin learns that routing stops Claude Code fetching the
    // organization's own policy before pasting it; fails_when=the routing
    // block is shown as an equal first choice with no warning;
    // no_claim=Claude Code's own behaviour.
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-block="tool-governance"]')
    );
    const shadow = el.shadowRoot!;
    const routing = shadow.querySelector<HTMLElement>(
      '[data-step="model-routing"]'
    )!;
    expect(routing).to.exist;
    const warning = routing
      .querySelector('[data-testid="routing-policy-warning"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(warning).to.include('stops fetching your organization');
    expect(warning).to.include(
      'Organization policy: not fetched with a custom ANTHROPIC_BASE_URL'
    );
    const details = routing.querySelector('sl-details')!;
    expect(details.open).to.be.false;
    expect(details.querySelector('[data-block="managed"]')).to.exist;
    const order = [...shadow.querySelectorAll('[data-block]')].map((n) =>
      n.getAttribute('data-block')
    );
    expect(order.indexOf('tool-governance')).to.be.lessThan(
      order.indexOf('managed')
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

  it('numbers the steps and collapses the form once connected', async () => {
    const el = await view();
    await waitUntil(
      () =>
        !!el
          .shadowRoot!.querySelector('claude-org-seats')
          ?.shadowRoot?.querySelector('[data-testid="no-seats"]')
    );
    const steps = [...el.shadowRoot!.querySelectorAll('h3.step')].map((h) =>
      h.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(steps).to.deep.equal([
      '1Connected organization',
      '2Paste one block into claude.ai',
      '3Check that it took effect',
    ]);
    const details = el.shadowRoot!.querySelector('sl-details.add-another')!;
    expect(details.getAttribute('summary')).to.equal(
      'Connect another organization'
    );
    expect(details.querySelector('form')).to.exist;
    expect(details.hasAttribute('open')).to.equal(false);
    expect(
      el.shadowRoot!.querySelector('[data-seat-summary]')!.textContent
    ).to.include('No seat has routed yet');
    // Before any seat routed there is nothing to reassure about.
    expect(el.shadowRoot!.textContent).not.to.include('No routing failures');
  });

  it('shows the connect form first when nothing is connected', async () => {
    rows = [];
    const el = await view();
    const first = el.shadowRoot!.querySelector('section.card')!;
    expect(first.querySelector('h3.step')!.textContent).to.include(
      'Connect your Claude organization'
    );
    expect(first.querySelector('form')).to.exist;
    expect(el.shadowRoot!.querySelector('sl-details.add-another')).to.equal(
      null
    );
  });

  it('keeps claimed ownership visible and lets an admin invite and revoke a seat', async () => {
    seats = [
      {
        email: 'member@example.com',
        linked_user_id: 'member',
        identity_state: 'claimed',
        first_seen_at: row.created_at,
        last_seen_at: row.updated_at,
      },
      {
        email: 'seat@example.com',
        linked_user_id: null,
        identity_state: 'verified',
        first_seen_at: row.created_at,
        last_seen_at: row.updated_at,
      },
    ];
    let pending: { id: string; email: string }[] = [];
    const invites =
      '/api/v1/account/claude-org-connections/conn-1/seat-invitations';
    fetchStub
      .withArgs(invites)
      .callsFake(async (_: string, init: RequestInit) => {
        if (init.method === 'POST') {
          expect(JSON.parse(String(init.body))).to.deep.equal({
            email: 'seat@example.com',
          });
          pending = [{ id: 'invitation', email: 'seat@example.com' }];
          return json({ email_sent: true });
        }
        return json(pending);
      });
    fetchStub
      .withArgs('/api/v1/invitations/invitation')
      .callsFake(async (_: string, init: RequestInit) => {
        expect(init.method).to.equal('DELETE');
        pending = [];
        return new Response(null, { status: 204 });
      });
    const el = await view();
    const root = el.shadowRoot!.querySelector('claude-org-seats')!.shadowRoot!;
    expect(root.querySelector('tbody tr')!.textContent).to.include('Claimed');
    expect(root.querySelector('tbody a')!.getAttribute('href')).to.include(
      '/users/member'
    );
    const toggle = root.querySelector('sl-switch')!;
    expect(toggle.checked).to.equal(false);
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => root.textContent!.includes('settings saved'));
    root
      .querySelector('tbody sl-button')!
      .dispatchEvent(new MouseEvent('click'));
    await waitUntil(() => root.textContent!.includes('Invitation pending'));
    root.querySelector('li sl-button')!.dispatchEvent(new MouseEvent('click'));
    await waitUntil(() => root.textContent!.includes('Invitation revoked'));
    expect(root.querySelector('li')).to.equal(null);
  });

  it('lists the seats that routed, newest first, with their member link', async () => {
    rows = [{ ...row, seat_count: 2, last_seat_at: new Date().toISOString() }];
    seats = [
      {
        email: 'jane.doe@example.com',
        linked_user_id: 'user-1',
        first_seen_at: '2026-01-01T00:00:00Z',
        last_seen_at: new Date().toISOString(),
      },
      {
        email: 'sam.lee@example.com',
        linked_user_id: null,
        first_seen_at: '2026-01-01T00:00:00Z',
        last_seen_at: '2026-01-02T00:00:00Z',
      },
    ];
    const el = await view();
    await waitUntil(
      () =>
        !!el
          .shadowRoot!.querySelector('claude-org-seats')
          ?.shadowRoot?.querySelector('[data-testid="seats"]')
    );
    const cells = [
      ...el
        .shadowRoot!.querySelector('claude-org-seats')!
        .shadowRoot!.querySelectorAll('[data-testid="seats"] tbody tr'),
    ].map((tr) => tr.querySelector('td')!.textContent!.trim());
    expect(cells).to.deep.equal([
      'jane.doe@example.com',
      'sam.lee@example.com',
    ]);
    expect(
      el
        .shadowRoot!.querySelector('claude-org-seats')!
        .shadowRoot!.querySelector<HTMLAnchorElement>(
          '[data-testid="seats"] a'
        )!
        .getAttribute('href')
    ).to.equal('/console/settings/users/user-1');
    expect(
      el
        .shadowRoot!.querySelector('[data-seat-summary]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.match(/2 seats routed · last just now/);
  });

  it('takes the org UUID out of a pasted admin URL', async () => {
    rows = [];
    const el = await view();
    const inputs = el.shadowRoot!.querySelectorAll('sl-input');
    (inputs[0] as HTMLInputElement).value = 'Example Team';
    inputs[0].dispatchEvent(new Event('sl-input'));
    (inputs[1] as HTMLInputElement).value =
      `https://claude.ai/admin-settings/organization?org=${ORG.toUpperCase()}`;
    inputs[1].dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    expect(inputs[1].getAttribute('help-text')).to.equal(`Using ${ORG}.`);
    el.shadowRoot!.querySelector('form')!.dispatchEvent(
      new Event('submit', { cancelable: true })
    );
    await settle();
    expect(posted).to.deep.include({ claude_organization_uuid: ORG });
  });

  it('refuses text without a UUID before calling the server', async () => {
    rows = [];
    const el = await view();
    const inputs = el.shadowRoot!.querySelectorAll('sl-input');
    (inputs[0] as HTMLInputElement).value = 'Example Team';
    inputs[0].dispatchEvent(new Event('sl-input'));
    (inputs[1] as HTMLInputElement).value = 'Example Team org';
    inputs[1].dispatchEvent(new Event('sl-input'));
    el.shadowRoot!.querySelector('form')!.dispatchEvent(
      new Event('submit', { cancelable: true })
    );
    await settle();
    await el.updateComplete;
    expect(posted).to.equal(undefined);
    expect(el.shadowRoot!.querySelector('.form-error')!.textContent).to.include(
      'Enter the organization UUID'
    );
  });

  it('wraps long JSON values instead of cutting them off', async () => {
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-block="managed"]')
    );
    const pre = el.shadowRoot!.querySelector('[data-block="managed"]')!;
    expect(getComputedStyle(pre).whiteSpace).to.equal('pre-wrap');
  });

  it('shows the remaining organization after the selected one is disconnected', async () => {
    rows = [row, { ...row, id: 'conn-2', name: 'Second Team' }];
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-block="managed"]')
    );
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-connection="conn-1"] [data-action="disconnect"]'
    )!.click();
    await answerConfirmDialog(true);
    await waitUntil(
      () =>
        !el.shadowRoot!.querySelector('[data-connection="conn-1"]') &&
        !!el.shadowRoot!.querySelector('[data-block="managed"]')
    );
    expect(
      el.shadowRoot!.querySelector('[data-connection="conn-2"]')!.className
    ).to.equal('selected');
  });
});
