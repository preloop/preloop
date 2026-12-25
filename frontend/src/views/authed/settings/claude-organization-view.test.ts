import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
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
  let pendingInvitations: { id: string; email: string }[];
  let block: Record<string, unknown>;
  let devices: Record<string, unknown>[];
  const syntheticKey = 'enro_example_test_fixture';
  const composed = {
    ...managed,
    composed_settings: {
      pluginConfigs: {
        'preloop@preloop': { options: { org: 'example-org' } },
      },
      hooks: {
        SessionStart: [
          {
            hooks: [
              {
                type: 'command',
                command: 'export X="${PRELOOP_ORG_ENROLL:-}"; exit 0',
              },
            ],
          },
        ],
      },
      env: { PRELOOP_ORG_HOOKS: '1', PRELOOP_ORG_ENROLL: syntheticKey },
    },
    revision: 'r1',
    sections: [
      {
        id: 'discovery',
        enabled: true,
        keys: ['enabledPlugins'],
        review_items: ['Load plugins or other code (1)'],
      },
    ],
    seats_on_revision: { current: 1, older: 0, unknown: 0 },
    enrollment_key_created_at: '2026-01-01T00:00:00Z',
  };
  function composerFixture(): void {
    rows = [
      {
        ...row,
        block_sections: ['tools', 'discovery'],
        discovery_enabled: true,
        bootstrap_mode: 'auto',
        hook_fail_mode: 'open',
        allow_device_opt_out: true,
      },
    ];
    block = { ...composed };
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    rows = [row];
    listStatus = 200;
    posted = undefined;
    seats = [];
    pendingInvitations = [];
    block = managed;
    devices = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        const method = init?.method ?? 'GET';
        if (path.endsWith('/managed-settings')) return json(block);
        if (path.includes('/devices?'))
          return json({
            items: devices,
            total: devices.length,
            offset: 0,
            limit: 25,
            bootstrap_counts: {},
            capacity: {
              active: devices.length,
              limit: 10,
              unidentified: devices.length ? 1 : 0,
              unidentified_limit: 1,
            },
          });
        if (method === 'POST' && /\/(devices|enrollment-key)\//.test(path)) {
          block = { ...block, revision: 'updated' };
          return json({});
        }
        if (path.endsWith('/seats')) return json(seats);
        if (path.endsWith('/seat-invitations')) return json(pendingInvitations);
        if (path.endsWith('/features'))
          return json({ features: { rbac: false } });
        if (method === 'POST') {
          posted = JSON.parse(init!.body as string);
          const created = { ...row, id: 'conn-2', ...(posted as object) };
          return json(created, 201);
        }
        if (method === 'PATCH') {
          const body = JSON.parse(init!.body as string);
          rows = [{ ...rows[0], ...body }];
          block = {
            ...block,
            revision: body.block_copied_revision ?? 'updated',
            block_copied_revision: body.block_copied_revision,
          };
          return json(rows[0]);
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

  // protects=one masked preview and exact clipboard JSON; fails_when=the key leaks or copy masks it; no_claim=OS clipboard (stub).
  it('masks the enrollment key, reveals it on request and copies the real block', async () => {
    composerFixture();
    const write = sinon.stub().resolves();
    sinon.stub(navigator, 'clipboard').value({ writeText: write });
    const shadow = (await view()).shadowRoot!;
    expect(shadow.querySelectorAll('pre')).to.have.length(1);
    const preview = shadow.querySelector('pre')!;
    expect(preview.tabIndex).to.equal(0);
    expect(getComputedStyle(preview).overflowY).to.equal('auto');
    expect(getComputedStyle(preview).maxHeight).not.to.equal('none');
    expect(preview.querySelector('.hljs-attr')).to.exist;
    const guide = shadow.querySelector('.paste-guide')!;
    expect(guide.querySelector('a')!.href).to.equal(
      'https://claude.ai/admin-settings/claude-code'
    );
    expect(guide.textContent!.replace(/\s+/g, ' ')).to.include('click Manage');
    expect(shadow.textContent).not.to.include(syntheticKey);
    expect(shadow.textContent).to.include('Load plugins or other code (1)');
    shadow.querySelector<HTMLElement>('[data-show-key]')!.click();
    await settle();
    expect(shadow.querySelector('pre')!.textContent).to.include(syntheticKey);
    shadow.querySelector<HTMLElement>('[data-copy-block]')!.click();
    await waitUntil(() => write.calledOnce);
    expect(JSON.parse(write.firstCall.args[0])).to.deep.equal(
      composed.composed_settings
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some(
          (c) =>
            c.args[1]?.body === JSON.stringify({ block_copied_revision: 'r1' })
        )
    );
  });

  // protects=routing credential guidance accompanies the copied header;
  // fails_when=the composer drops the server note; no_claim=vendor delivery.
  it('shows the signed header note when model routing is selected', async () => {
    composerFixture();
    const note = 'Treat the signed routing header value like a credential.';
    rows = [{ ...rows[0], block_sections: ['tools', 'routing'] }];
    block = {
      ...block,
      composed_settings: managed.managed_settings,
      sections: [
        { id: 'routing', enabled: true, keys: ['env'], review_items: [] },
      ],
      notes: [note],
    };
    expect((await view()).shadowRoot!.textContent).to.include(note);
  });

  // protects=one paste target even without discovery; fails_when=legacy hooks compete with the main Copy button; no_claim=hook execution.
  it('keeps credentialed hooks available separately when discovery is off', async () => {
    composerFixture();
    rows = [
      { ...rows[0], block_sections: ['tools'], discovery_enabled: false },
    ];
    block = { ...block, composed_settings: toolSettings, sections: [] };
    const root = (await view()).shadowRoot!;
    expect(root.querySelectorAll('pre')).to.have.length(1);
    expect(root.querySelector('[data-download-hooks]')).to.exist;
    expect(root.querySelector('[data-action="copy-hooks"]')).to.be.null;
  });

  for (const initialMode of ['auto', 'offer'] as const) {
    // protects=first enable uses the server's pilot default; fails_when=every org silently installs an agent; no_claim=platform signing.
    it(`starts a new deployment with ${initialMode} selected`, async () => {
      composerFixture();
      rows = [
        { ...rows[0], block_sections: ['tools'], discovery_enabled: false },
      ];
      block = {
        ...block,
        initial_bootstrap_mode: initialMode,
        enrollment_key_created_at: null,
      };
      const shadow = (await view()).shadowRoot!;
      shadow.querySelector<HTMLInputElement>('[name="discovery"]')!.click();
      await waitUntil(() =>
        fetchStub.getCalls().some((c) => c.args[1]?.method === 'PATCH')
      );
      const call = fetchStub
        .getCalls()
        .find((c) => c.args[1]?.method === 'PATCH')!;
      expect(JSON.parse(call.args[1].body).bootstrap_mode).to.equal(
        initialMode
      );
    });
  }

  for (const [selector, patch] of [
    ['[name="bootstrap_mode"][value="offer"]', { bootstrap_mode: 'offer' }],
    ['[name="hook_fail_mode"][value="closed"]', { hook_fail_mode: 'closed' }],
    ['[name="allow_device_opt_out"]', { allow_device_opt_out: false }],
    [
      '[name="local_setup"]',
      { block_sections: ['tools', 'discovery', 'local_setup'] },
    ],
    ['[name="overlay"]', { block_sections: ['tools', 'discovery', 'overlay'] }],
    [
      '[name="discovery"]',
      { block_sections: ['tools'], discovery_enabled: false },
    ],
  ] as const) {
    // protects=saved policy and refreshed revision; fails_when=a control changes only in the DOM; no_claim=server persistence (fetch fixture).
    it(`saves ${selector} then fetches the block`, async () => {
      composerFixture();
      const shadow = (await view()).shadowRoot!;
      shadow.querySelector<HTMLInputElement>(selector)!.click();
      await waitUntil(() =>
        fetchStub.getCalls().some((c) => c.args[1]?.method === 'PATCH')
      );
      const call = fetchStub
        .getCalls()
        .find((c) => c.args[1]?.method === 'PATCH')!;
      expect(JSON.parse(call.args[1].body)).to.deep.equal(patch);
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .filter((c) => String(c.args[0]).endsWith('/managed-settings'))
            .length === 2
      );
    });
  }

  // protects=stale banner follows observed revisions; fails_when=it persists after reports catch up; no_claim=next-session delivery.
  it('refreshes device revisions, seat identity and pending invitations', async () => {
    composerFixture();
    let finishInitial!: (response: Response) => void;
    fetchStub
      .withArgs(sinon.match(/\/seats$/))
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (finishInitial = resolve)));
    block = { ...block, seats_on_revision: { older: 3 } };
    const shadow = (await view()).shadowRoot!;
    expect(shadow.querySelector('[data-stale]')!.textContent).to.include(
      '3 devices'
    );
    block = { ...block, seats_on_revision: { older: 0 } };
    const now = new Date().toISOString();
    seats = [
      {
        email: 'seat@example.com',
        identity_state: 'verified',
        first_seen_at: now,
        last_seen_at: now,
      },
    ];
    pendingInvitations = [{ id: 'invite-1', email: 'seat@example.com' }];
    shadow.querySelector<HTMLElement>('[data-refresh-devices]')!.click();
    await waitUntil(() => !shadow.querySelector('[data-stale]'));
    const seatPanel = shadow.querySelector('claude-org-seats')!.shadowRoot!;
    await waitUntil(() =>
      seatPanel.textContent!.includes('Invitation pending')
    );
    finishInitial(json([]));
    await settle();
    expect(seatPanel.querySelector('tbody sl-badge')!.textContent).to.include(
      'Verified'
    );
  });

  // protects=copy history warns before the next report; fails_when=only device counts are checked; no_claim=what actually got pasted.
  it('shows a warning when the last copied revision differs', async () => {
    composerFixture();
    block = { ...block, block_copied_revision: 'previous' };
    expect((await view()).shadowRoot!.querySelector('[data-stale]')).to.exist;
  });

  it('shows capacity before the first claim', async () => {
    composerFixture();
    const shadow = (await view()).shadowRoot!;
    const summary = shadow.querySelector(
      '[data-device-capacity]'
    )!.textContent!;
    expect(summary).to.include('Active devices: 0 of 10');
    expect(summary).not.to.include('must report');
  });

  // protects=device identity, coverage, reasons and stale reports; fails_when=a reported state is hidden; no_claim=real device bootstrap.
  it('renders device coverage, identity and fleet links', async () => {
    composerFixture();
    devices = [
      'none',
      'enrolled',
      'opted_out',
      'offboarding',
      'offboarded',
      'failed',
      'skipped',
    ].map((state, i) => ({
      id: String(i),
      bootstrap_state: state,
      bootstrap_reason: state === 'failed' ? 'checksum_mismatch' : 'container',
      identity_state: i ? 'verified' : 'claimed',
      verified_via: 'admin',
      policy_revision: i ? 'old' : 'r1',
      device_label: 'Test Mac',
      workstation_fingerprint: 'abc',
      member_user_id: 'user-1',
      last_report_at: '2025-01-01T00:00:00Z',
    }));
    const shadow = (await view()).shadowRoot!;
    const text = shadow.querySelector('[data-devices]')!.textContent!;
    const summary = shadow.querySelector(
      '[data-device-capacity]'
    )!.textContent!;
    expect(summary.replace(/\s+/g, ' ')).to.include(
      'Without seat email: 1 of 1'
    );
    expect(summary).to.include('New devices must report a seat email.');
    for (const word of [
      'Plugin + agent',
      'Opted out',
      'Offboarding',
      'Offboarded',
      'Failed: download did not match its checksum',
      'Skipped: container',
      'Verified (admin)',
      'Claimed',
      'No report since',
      'Email not reported',
      'Current',
      'Older',
    ])
      expect(text).to.include(word);
    expect(
      shadow.querySelector('[data-devices] a[href$="/devices/abc"]')!
        .textContent
    ).to.include('Test Mac');
  });

  // protects=issue #2870: a device whose latest report was stateless shows "Read-only environment" next to its coverage; fails_when=the badge is missing, shows on other rows, or replaces the skipped reason; no_claim=how the plugin detects a read-only directory.
  it('marks devices that report from a read-only environment', async () => {
    composerFixture();
    devices = [
      {
        id: 'ro',
        seat_email: 'jane.doe@example.com',
        bootstrap_state: 'skipped',
        bootstrap_reason: 'container',
        identity_state: 'verified',
        verified_via: 'gateway',
        stateless: true,
        last_report_at: new Date().toISOString(),
      },
      {
        id: 'rw',
        seat_email: 'john.doe@example.com',
        bootstrap_state: 'enrolled',
        bootstrap_reason: null,
        identity_state: 'verified',
        verified_via: 'gateway',
        stateless: false,
        last_report_at: new Date().toISOString(),
      },
    ];
    const shadow = (await view()).shadowRoot!;
    const rows = shadow.querySelectorAll('[data-devices] tbody tr');
    expect(rows.length).to.equal(2);
    expect(rows[0].textContent).to.include('Skipped: container');
    expect(rows[0].querySelector('[data-stateless]')!.textContent).to.include(
      'Read-only environment'
    );
    expect(rows[1].querySelector('[data-stateless]')).to.not.exist;
    expect(rows[1].textContent).to.not.include('Read-only environment');
  });

  for (const action of [
    'rotate',
    'revoke',
    'verify',
    'reject',
    'offboard',
    'offboard-all',
  ]) {
    // protects=confirmed actions target the selected connection and device; fails_when=cancel writes or the route is wrong; no_claim=server-side action (stub).
    it(`confirms ${action} before calling its endpoint`, async () => {
      composerFixture();
      devices = [
        { id: 'dev-1', identity_state: 'claimed', bootstrap_state: 'none' },
      ];
      const shadow = (await view()).shadowRoot!;
      const button = shadow.querySelector<HTMLElement>(
        `[data-action="${action}"]`
      )!;
      const closed = () =>
        new Promise((resolve) =>
          document
            .querySelector('confirm-dialog')!
            .shadowRoot!.querySelector('sl-dialog')!
            .addEventListener('sl-after-hide', resolve, { once: true })
        );
      button.click();
      await waitUntil(
        () =>
          !!document
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('sl-dialog[open]')
      );
      const cancelled = closed();
      await answerConfirmDialog(false);
      await cancelled;
      expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'POST')).to
        .be.false;
      button.click();
      const confirmed = closed();
      await answerConfirmDialog(true);
      await confirmed;
      const path =
        action === 'rotate' || action === 'revoke'
          ? `enrollment-key/${action}`
          : action === 'offboard-all'
            ? 'devices/offboard-all'
            : `devices/dev-1/${action}`;
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some(
            (c) =>
              c.args[1]?.method === 'POST' &&
              String(c.args[0]).endsWith(`/conn-1/${path}`)
          )
      );
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .filter((c) => String(c.args[0]).endsWith('/managed-settings'))
            .length === 2
      );
    });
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
    expect(first.textContent).to.include('/status');
    expect(first.textContent?.replace(/\s+/g, ' ')).to.include(
      'Enterprise managed settings (remote)'
    );
    expect(first.textContent).to.include('verify routing');
    expect(first.querySelector('form')).to.exist;
    expect(el.shadowRoot!.querySelector('sl-details.add-another')).to.equal(
      null
    );
  });

  it('explains why a disabled connection cannot invite a verified seat', async () => {
    rows = [{ ...row, enabled: false }];
    seats = [
      {
        email: 'seat@example.com',
        linked_user_id: null,
        identity_state: 'verified',
        first_seen_at: row.created_at,
        last_seen_at: row.updated_at,
      },
    ];
    const el = await view();
    const root = el.shadowRoot!.querySelector('claude-org-seats')!.shadowRoot!;
    const invite = root.querySelector('tbody sl-button')!;
    expect(invite.disabled).to.equal(true);
    expect(root.querySelector('tbody')!.textContent).to.include(
      'Enable this connection to invite seats.'
    );
    invite.click();
    await settle();
    expect(
      fetchStub
        .getCalls()
        .some(
          ({ args }) =>
            String(args[0]).endsWith('/seat-invitations') &&
            args[1]?.method === 'POST'
        )
    ).to.equal(false);
  });

  it('explains claimed seats and allows manual invitations without auto-invite', async () => {
    seats = [
      {
        email: 'seat@example.com',
        linked_user_id: null,
        identity_state: 'claimed',
        first_seen_at: row.created_at,
        last_seen_at: row.updated_at,
      },
    ];
    const el = await view();
    const root = el.shadowRoot!.querySelector('claude-org-seats')!.shadowRoot!;
    const invite = () => root.querySelector('tbody sl-button')!;
    expect(invite().disabled).to.equal(true);
    expect(root.querySelector('tbody')!.textContent).to.include(
      'Invite claimed seats too'
    );
    const toggle = root.querySelector('.options sl-switch')!;
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => !invite().disabled);
    expect(root.querySelector('sl-switch')!.checked).to.equal(false);
    expect(root.querySelector('tbody')!.textContent).not.to.include(
      'Invite claimed seats too'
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

  it('links devices and seats to the member in the new console', async () => {
    composerFixture();
    devices = [
      {
        id: 'device-1',
        bootstrap_state: 'none',
        identity_state: 'verified',
        member_user_id: 'user-1',
      },
    ];
    seats = [
      {
        linked_user_id: 'user-1',
        identity_state: 'verified',
        first_seen_at: row.created_at,
        last_seen_at: row.updated_at,
      },
    ];
    setNewConsoleForTest(true);
    try {
      const root = (await view()).shadowRoot!;
      const table = root.querySelector('claude-org-seats')!.shadowRoot!;
      const link = 'a[href="/console/people/user-1"]';
      expect(root.querySelector(`[data-devices] ${link}`)).to.exist;
      expect(table.querySelector(link)).to.exist;
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('lists seats whose plugin could not install as not checked', async () => {
    rows = [
      {
        ...row,
        plugin_read_only_seats: 2,
        plugin_not_installed_seats: 1,
        plugin_missing_last_at: new Date().toISOString(),
      },
    ];
    const el = await view();
    const warning = el.shadowRoot!.querySelector('[data-plugin-read-only]')!;
    expect(warning.getAttribute('role')).to.equal('status');
    expect(warning.textContent!.replace(/\s+/g, ' ')).to.include(
      '2 seats: plugin could not install (read-only ~/.claude/plugins). Extensions on them are not checked.'
    );
    expect(
      el
        .shadowRoot!.querySelector('[data-plugin-not-installed]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.include('1 seat started a session before the plugin was installed');
  });

  it('shows nothing about the plugin when every seat has it', async () => {
    const el = await view();
    expect(el.shadowRoot!.querySelector('[data-plugin-read-only]')).to.equal(
      null
    );
    expect(
      el.shadowRoot!.querySelector('[data-plugin-not-installed]')
    ).to.equal(null);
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

  // protects=an org connected in another account needs an explicit second click that sends transfer; fails_when=the warning is shown as a plain error or the retry omits transfer; no_claim=the server's handover.
  it('asks before connecting an organization another account holds', async () => {
    rows = [];
    const bodies: Record<string, unknown>[] = [];
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        if (
          init?.method === 'POST' &&
          !/\/(devices|enrollment-key)\//.test(path)
        ) {
          const body = JSON.parse(init.body as string);
          bodies.push(body);
          if (!body.transfer)
            return json(
              {
                detail: {
                  code: 'connected_in_another_account',
                  message:
                    'This Claude organization is connected in another Preloop account.',
                },
              },
              409
            );
          posted = body;
          return json({ ...row, id: 'conn-2', ...body }, 201);
        }
        if (path.endsWith('/managed-settings')) return json(managed);
        if (path.endsWith('/features'))
          return json({ features: { rbac: false } });
        return json(rows);
      }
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
    const warning = el.shadowRoot!.querySelector('[data-transfer-warning]');
    expect(warning?.textContent).to.contain('another Preloop account');
    expect(el.shadowRoot!.querySelector('.form-error')).to.equal(null);
    expect(posted).to.equal(undefined);
    (
      el.shadowRoot!.querySelector(
        '[data-action="connect-transfer"]'
      ) as HTMLElement
    ).click();
    await settle();
    expect(bodies).to.have.length(2);
    expect(bodies[1]).to.deep.include({
      claude_organization_uuid: ORG,
      transfer: true,
    });
  });

  // protects=the transfer warning is visible when the form sits in the collapsed "Connect another organization" section; fails_when=the section stays closed and hides it; no_claim=none.
  it('opens the add-another section to show the transfer warning', async () => {
    const el = await view();
    const section = el.shadowRoot!.querySelector(
      'sl-details.add-another'
    ) as HTMLElement & { open: boolean };
    expect(section.open).to.equal(false);
    (el as unknown as { transferWarning: string }).transferWarning =
      'This Claude organization is connected in another Preloop account.';
    await el.updateComplete;
    expect(section.open).to.equal(true);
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
