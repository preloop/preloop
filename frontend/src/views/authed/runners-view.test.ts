import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import sinon from 'sinon';

import '../../components/view-header.ts';
import './runners-view';
import {
  runnerHostLabel,
  runnerOwnerLabel,
  type RunnersView,
} from './runners-view';
import { invalidateApiCaches } from '../../api';
import { resetRunLocation } from '../../utils/run-location';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';

const SESSION_OPTIONS = {
  runner_id: 'r',
  online: true,
  sessions_available: true,
  harnesses: [
    {
      harness: 'copilot_cli',
      display_name: 'GitHub Copilot CLI',
      session_mode: 'resume',
      models: [{ id: 'auto', source: 'static' }],
      available: true,
    },
  ],
  authorized_directories: [
    { id: 'dir_api', label: 'api', mode: 'write', harnesses: 'all' },
  ],
  checkout_sources: [],
  limits: { max_concurrent: 2, active: 0, idle_timeout_seconds: 1800 },
};

describe('RunnersView', () => {
  let fetchStub: sinon.SinonStub;
  let onRunnerMessage: ((message: unknown) => void) | undefined;

  function createFetchStub(
    runners: unknown[] = [],
    account: {
      default_runner_pool?: string | null;
      hosted_minutes_remaining?: number | null;
    } = {},
    options: {
      failPatch?: boolean;
      deleteConflict?: boolean;
      permissions?: string[] | null;
      flowGrants?: unknown[];
    } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const json = (data: unknown, status = 200) =>
          new Response(JSON.stringify(data), {
            status,
            headers: { 'Content-Type': 'application/json' },
          });
        if (url.includes('/scheduling')) {
          return json({
            ...(runners[0] as object),
            ...JSON.parse(String(init?.body || '{}')),
          });
        }
        if (url.includes('/concurrency')) {
          const body = JSON.parse(String(init?.body || '{}')) as {
            concurrency?: number;
          };
          const runner = (runners[0] || {}) as Record<string, unknown>;
          return json({
            ...runner,
            concurrency: body.concurrency,
            capacity: body.concurrency,
          });
        }
        const method = String(init?.method || 'GET').toUpperCase();
        if (url.includes('/api/v1/runners/') && url.endsWith('/token')) {
          const runner = (runners[0] || {}) as Record<string, unknown>;
          return json({ ...runner, token: 'prl_runner_example' });
        }
        if (url.includes('/api/v1/runners/') && method === 'DELETE') {
          if (options.deleteConflict && !url.includes('force=true')) {
            return json(
              {
                detail:
                  'Runner holds 1 active execution(s). Stop them first, or retry with force=true to halt them and delete the runner.',
              },
              409
            );
          }
          return json({
            id: (runners[0] as { id?: string })?.id,
            deleted: true,
            halted_execution_ids: url.includes('force=true')
              ? ['22222222-2222-4222-8222-222222222222']
              : [],
          });
        }
        if (url.includes('/api/v1/auth/users/me') && options.permissions) {
          return json({ id: 'user-1', permissions: options.permissions });
        }
        if (url.includes('/api/v1/features')) {
          return json({ edition, features: {} });
        }
        if (url.includes('/api/v1/runner-flow-grants')) {
          if (method === 'DELETE') return json({ id: 'grant-1' });
          return json(options.flowGrants ?? []);
        }
        if (url.includes('/session-options')) {
          return json(SESSION_OPTIONS);
        }
        if (url.includes('/api/v1/runners')) {
          return json(runners);
        }
        if (url.includes('/api/v1/account/details')) {
          const method = String(init?.method || 'GET').toUpperCase();
          if (method === 'PATCH') {
            if (options.failPatch) {
              return json(
                { detail: 'Failed to update account organization' },
                400
              );
            }
            const body = JSON.parse(String(init?.body || '{}')) as {
              default_runner_pool?: string | null;
            };
            return json({
              id: 'acct-1',
              organization_name: 'Example Org',
              default_runner_pool: body.default_runner_pool ?? null,
              created_at: '2026-09-04T00:00:00Z',
              updated_at: '2026-09-04T00:00:00Z',
            });
          }
          return json({
            id: 'acct-1',
            organization_name: 'Example Org',
            default_runner_pool: account.default_runner_pool ?? null,
            hosted_minutes_remaining: account.hosted_minutes_remaining ?? null,
            created_at: '2026-09-04T00:00:00Z',
            updated_at: '2026-09-04T00:00:00Z',
          });
        }
        return json({ detail: `Unhandled: ${url}` });
      });
  }

  let edition = 'cloud';

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    onRunnerMessage = undefined;
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((_topic: string, callback: (message: unknown) => void) => {
        onRunnerMessage = callback;
        return () => undefined;
      });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    resetRunLocation();
    edition = 'cloud';
    resetConfirmDialogForTests();
  });

  /**
   * Answers the console confirm dialog: clicks the button labelled `label`
   * (the confirm label, or "Cancel"). Returns the dialog's message text.
   */
  async function answerConfirm(label: string): Promise<string> {
    let button: HTMLElement | undefined;
    let dialog: HTMLElement | null = null;
    await waitUntil(() => {
      dialog = document.body.querySelector('confirm-dialog');
      button = [...(dialog?.shadowRoot?.querySelectorAll('sl-button') || [])]
        .map((candidate) => candidate as HTMLElement)
        .find((candidate) => candidate.textContent?.trim() === label);
      return Boolean(button);
    }, `confirm dialog with "${label}" did not open`);
    const text = (dialog as HTMLElement | null)?.shadowRoot?.textContent || '';
    button!.click();
    return text;
  }

  it('marks the runner a device page linked to, from the route', async () => {
    const runner = (id: string, name: string) => ({
      id,
      name,
      hostname: `${name}.local`,
      os: 'darwin',
      arch: 'arm64',
      labels: [],
      status: 'online',
      last_heartbeat: '2026-08-17T10:00:00Z',
      current_execution_id: null,
      registered_by_email: 'ops@example.com',
    });
    const first = '11111111-1111-4111-8111-111111111111';
    const second = '33333333-3333-4333-8333-333333333333';
    fetchStub = createFetchStub([
      runner(first, 'office-mac'),
      runner(second, 'build-box'),
    ]);
    // The router builds the view before it writes the destination URL, so
    // the location still holds the previous page's query here.
    const element = document.createElement('runners-view') as RunnersView;
    element.onBeforeEnter({ search: `?runner=${first}` });
    document.body.append(element);
    try {
      await waitUntil(
        () => !(element as unknown as { loading: boolean }).loading
      );
      await element.updateComplete;
      const row = (id: string) =>
        element.shadowRoot!.querySelector(`tr[data-runner-id="${id}"]`)!;
      expect(row(first).getAttribute('aria-current')).to.equal('true');
      expect(row(first).classList.contains('linked')).to.equal(true);
      // The same view is reused for another runner's link.
      element.onBeforeEnter({ search: `?runner=${second}` });
      await element.updateComplete;
      expect(row(first).getAttribute('aria-current')).to.equal('false');
      expect(row(second).getAttribute('aria-current')).to.equal('true');
    } finally {
      element.remove();
    }
  });

  it('lists always-allowed flows for the owner and revokes one', async () => {
    const id = '11111111-1111-4111-8111-111111111111';
    fetchStub = createFetchStub(
      [
        {
          id,
          name: 'office-mac',
          hostname: 'office-mac.local',
          os: 'darwin',
          arch: 'arm64',
          labels: [],
          status: 'online',
          last_heartbeat: '2026-08-17T10:00:00Z',
          current_execution_id: null,
          registered_by_user_id: 'user-1',
          flow_execution_consent: 'ask_me',
        },
      ],
      {},
      {
        permissions: ['execute_flows'],
        flowGrants: [
          {
            id: 'grant-1',
            runner_id: id,
            flow_id: 'flow-1',
            flow_name: 'Nightly review',
            created_at: '2026-08-17T10:00:00Z',
          },
        ],
      }
    );
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !!element.shadowRoot!.querySelector('.flow-grant'),
      'grant not rendered'
    );
    expect(
      element.shadowRoot!.querySelector('.flow-grant')!.textContent
    ).to.contain('Nightly review');
    (
      element.shadowRoot!.querySelector('.revoke-flow-grant') as HTMLElement
    ).click();
    await waitUntil(
      () => !element.shadowRoot!.querySelector('.flow-grant'),
      'grant not removed'
    );
    expect(
      fetchStub
        .getCalls()
        .some(
          (c) =>
            String(c.args[0]).includes('/runner-flow-grants/grant-1') &&
            (c.args[1] as RequestInit)?.method === 'DELETE'
        )
    ).to.equal(true);
  });

  it('renders the runners list', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'online',
        last_heartbeat: '2026-08-17T10:00:00Z',
        current_execution_id: '22222222-2222-4222-8222-222222222222',
        registered_by_email: 'ops@example.com',
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;

    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading,
      'Runners view did not finish loading'
    );
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header).to.exist;
    expect(header?.getAttribute('headerText')).to.equal('Runners');
    expect(element.shadowRoot?.textContent).to.contain('office-mac');
    expect(element.shadowRoot?.textContent).to.contain('ops@example.com');
    expect(element.shadowRoot?.textContent).to.contain('local');
    // A label is a tag, not a state: the tag recipe, never a primary pill
    // (an sl-badge with no variant falls back to primary).
    const label = element.shadowRoot?.querySelector('.labels sl-badge');
    expect(label?.classList.contains('tag-chip')).to.equal(true);
    expect(label?.getAttribute('variant')).to.equal('neutral');
    const control = element.shadowRoot?.querySelector(
      'preloop-runner-pool-select'
    );
    expect(control).to.exist;
    expect(control?.shadowRoot?.textContent).to.contain(
      'Auto (default): private first, then hosted'
    );
    expect(control?.shadowRoot?.textContent).to.contain('Preloop hosted only');
  });

  it('opens the new session dialog for an online runner', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        status: 'online',
        labels: [],
      },
      {
        id: '33333333-3333-4333-8333-333333333333',
        name: 'ci-once',
        status: 'online',
        ephemeral: true,
        labels: [],
      },
      {
        id: '44444444-4444-4444-8444-444444444444',
        name: 'old-box',
        status: 'offline',
        labels: [],
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading,
      'Runners view did not finish loading'
    );
    await element.updateComplete;

    const buttons = [
      ...element.shadowRoot!.querySelectorAll('sl-button.new-session'),
    ];
    // Ephemeral CI runners never host sessions.
    expect(buttons).to.have.length(2);
    expect(buttons[1].hasAttribute('disabled')).to.equal(true);
    const dialog = element.shadowRoot!.querySelector(
      'new-runner-session-dialog'
    )!;
    expect(dialog.hasAttribute('open')).to.equal(false);
    (buttons[0] as HTMLElement).click();
    await element.updateComplete;
    expect(dialog.hasAttribute('open')).to.equal(true);
    expect(dialog.getAttribute('runner-id')).to.equal(
      '11111111-1111-4111-8111-111111111111'
    );
    await waitUntil(
      () => (dialog as any).options !== null,
      'session options did not load'
    );
    await (dialog as any).updateComplete;
    expect(dialog.shadowRoot!.querySelector('sl-alert.error')).to.not.exist;
    expect(
      dialog
        .shadowRoot!.querySelector('sl-select.harness')!
        .getAttribute('value')
    ).to.equal('copilot_cli');
  });

  const copilotInventory = {
    schema: 1,
    generated_at: '2026-10-16T09:00:00Z',
    hash: 'sha256:' + 'a'.repeat(64),
    entries: [
      {
        harness: 'copilot_cli',
        display_name: 'GitHub Copilot CLI',
        version: '1.0.95',
        login_state: 'signed_in',
        login_source: 'stored',
        account_host: 'github.com',
        governance: 'governed',
        support_level: 'flows_and_sessions',
        enabled: true,
        sessions_enabled: false,
        session_mode: 'resume',
        billing: 'seat',
        models: [
          { id: 'auto', source: 'static' },
          { id: 'claude-sonnet-4.6', source: 'configured' },
        ],
        generated_profile: 'copilot',
        capabilities: ['host_exec', 'copilot_cli'],
      },
      {
        harness: 'cursor_cli',
        display_name: 'Cursor CLI',
        login_state: 'signed_out',
        login_source: 'cli_status',
        governance: 'ungoverned',
        support_level: 'flows_only',
        enabled: false,
        sessions_enabled: false,
        session_mode: 'none',
        billing: 'seat',
        models: [],
        capabilities: [],
      },
    ],
  };

  async function renderWith(runners: unknown[]) {
    fetchStub = createFetchStub(runners);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
    return element;
  }

  it('names owner and host on one line under the runner name', async () => {
    expect(runnerOwnerLabel({ owner_name: 'Nyota Uhura' })).to.equal(
      'Nyota Uhura'
    );
    expect(
      runnerOwnerLabel({ registered_by_email: 'ops@example.com' })
    ).to.equal('ops@example.com');
    expect(runnerOwnerLabel({})).to.equal('Unknown owner');
    expect(
      runnerHostLabel({ hostname: 'uhura-mbp', os: 'darwin', arch: 'arm64' })
    ).to.equal('uhura-mbp (darwin/arm64)');
    expect(runnerHostLabel({})).to.equal('unknown host');
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'uhura-local',
        hostname: 'uhura-mbp',
        os: 'darwin',
        arch: 'arm64',
        labels: [],
        status: 'online',
        last_heartbeat: '2026-08-17T10:00:00Z',
        current_execution_id: null,
        registered_by_email: 'uhura@example.dev',
        owner_name: 'Nyota Uhura',
      },
    ]);
    const headers = [...element.shadowRoot!.querySelectorAll('th')].map((th) =>
      th.textContent!.trim()
    );
    expect(headers.slice(0, 3)).to.deep.equal([
      'Runner',
      'Status',
      'Harnesses',
    ]);
    expect(headers).to.not.include('Registered by');
    const identity = element.shadowRoot!.querySelector('.runner-identity')!;
    expect(identity.textContent).to.contain('uhura-local');
    expect(identity.textContent).to.contain('Nyota Uhura');
    expect(identity.textContent).to.contain('uhura-mbp (darwin/arm64)');
    expect(element.shadowRoot!.querySelector('.hosted-row')).to.equal(null);
  });

  async function renderWithHosted(runners: unknown[], minutes: number) {
    fetchStub = createFetchStub(runners, { hosted_minutes_remaining: minutes });
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => element.shadowRoot!.querySelector('.hosted-row') !== null,
      'hosted row did not render'
    );
    return element;
  }

  it('lists the Preloop hosted runner first from the account balance', async () => {
    const element = await renderWithHosted(
      [
        {
          id: '11111111-1111-4111-8111-111111111111',
          name: 'scotty-local',
          hostname: 'scotty-xps',
          labels: [],
          status: 'online',
          current_execution_id: null,
        },
      ],
      412
    );
    const rows = element.shadowRoot!.querySelectorAll('tbody tr');
    expect(rows[0].classList.contains('hosted-row')).to.equal(true);
    expect(rows[0].textContent).to.contain('Preloop hosted');
    expect(rows[0].textContent).to.contain('Available');
    expect(rows[0].textContent).to.contain('412 hosted minutes left');
  });

  it('says where runs go on a self-hosted server and shows no minutes', async () => {
    edition = 'oss';
    fetchStub = createFetchStub([], { hosted_minutes_remaining: 0 });
    const element = await fixture<RunnersView>(
      html`<runners-view></runners-view>`
    );
    const text = () =>
      element.shadowRoot!.querySelector('view-header')!.outerHTML +
      element.shadowRoot!.textContent;
    await waitUntil(() => text().includes('this installation'));
    expect(text()).to.not.contain('Preloop hosted');
    expect(text()).to.not.contain('minutes');
  });

  it('shows the hosted runner instead of the empty state when no runner is registered', async () => {
    const element = await renderWithHosted([], 0);
    const row = element.shadowRoot!.querySelector('.hosted-row')!;
    expect(row.textContent).to.contain('Out of minutes');
    const header = element.shadowRoot!.querySelector('view-header')!;
    expect(header.getAttribute('description')).to.contain('Preloop hosted');
    expect(row.querySelector('sl-badge')!.getAttribute('variant')).to.equal(
      'warning'
    );
    expect(element.shadowRoot!.querySelector('.empty-state')).to.equal(null);
  });

  it('lists unmanaged terminal panes as metadata without inventing sessions', async () => {
    const element = await renderWith([
      {
        id: 'runner-1',
        name: 'Example device',
        status: 'online',
        harness_inventory: {
          schema: 1,
          hash: 'inventory-1',
          generated_at: '2026-11-26T12:00:00Z',
          entries: [],
          herdr: {
            protocol: 22,
            observe_enabled: true,
            prompt_enabled: false,
            agents: [
              {
                harness_kind: 'codex',
                cwd: '/example/project',
                workspace_label: 'Example workspace',
                tab_label: 'Development',
                pane_id: 'pane-1',
                terminal_title: '<script>example</script>',
                runtime_session_id: null,
                managed: false,
              },
              {
                harness_kind: 'claude_code',
                pane_id: 'pane-2',
                runtime_session_id: 'session-2',
                managed: true,
              },
            ],
          },
        },
      },
    ]);
    const panes = element.shadowRoot!.querySelectorAll('[data-unmanaged-pane]');
    expect(panes.length).to.equal(1);
    expect(panes[0].textContent).to.contain('Unmanaged agent');
    expect(panes[0].textContent).to.contain('/example/project');
    expect(panes[0].textContent?.replace(/\s+/g, ' ')).to.contain(
      'Example workspace / Development'
    );
    expect(panes[0].textContent).to.contain('Replies are not visible');
    expect(panes[0].querySelector('script')).to.equal(null);
  });

  it('renders the harness inventory with login, governance, models and billing', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        harness_inventory: copilotInventory,
        harness_inventory_updated_at: '2026-10-16T09:00:00Z',
      },
    ]);
    const harnesses = element.shadowRoot?.querySelectorAll('details.harness');
    expect(harnesses).to.have.lengthOf(2);
    const copilot = harnesses?.[0];
    expect(copilot?.getAttribute('data-harness')).to.equal('copilot_cli');
    const text = copilot?.textContent || '';
    expect(text).to.contain('GitHub Copilot CLI');
    expect(text).to.contain('signed in');
    expect(text).to.contain('1.0.95');
    expect(text).to.contain('github.com');
    expect(text).to.contain('Governed');
    expect(text).to.contain('Seat (not metered by gateway)');
    expect(text).to.contain('claude-sonnet-4.6');
    expect(harnesses?.[1]?.textContent).to.contain('disabled');
    expect(element.shadowRoot?.querySelector('.inventory-unknown')).to.not
      .exist;
  });

  it('links a runner with a signed-in Cursor CLI to a new Cursor flow', async () => {
    const cursorEntry = {
      harness: 'cursor_cli',
      display_name: 'Cursor CLI',
      login_state: 'signed_in',
      login_source: 'cli',
      governance: 'partial',
      support_level: 'flows_only',
      enabled: true,
      sessions_enabled: false,
      session_mode: 'none',
      billing: 'seat',
      models: [{ id: 'auto', source: 'profile' }],
      generated_profile: 'cursor',
      capabilities: ['host_exec', 'cursor_cli'],
    };
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'jane-mac',
        status: 'online',
        capabilities: {
          host_exec_profiles: [
            { name: 'cursor', capabilities: ['host_exec', 'cursor_cli'] },
          ],
        },
        harness_inventory: {
          schema: 1,
          generated_at: '2026-11-23T10:00:00Z',
          hash: 'c1',
          entries: [cursorEntry],
        },
      },
      {
        id: '22222222-2222-4222-8222-222222222222',
        name: 'build-box',
        status: 'online',
        capabilities: { host_exec_profiles: [] },
        harness_inventory: {
          schema: 1,
          generated_at: '2026-11-23T10:00:00Z',
          hash: 'c2',
          entries: [{ ...cursorEntry, login_state: 'signed_out' }],
        },
      },
    ]);
    const links = element.shadowRoot!.querySelectorAll('a[data-use-in-flow]');
    expect(links).to.have.lengthOf(1);
    expect(links[0].getAttribute('href')).to.equal(
      '/console/flows/new?agent_type=cursor&runner_pool=11111111-1111-4111-8111-111111111111'
    );
  });

  it('shows inventory unknown for a runner that predates the inventory', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'old-runner',
        status: 'online',
        harness_inventory: null,
      },
    ]);
    const unknown = element.shadowRoot?.querySelector('.inventory-unknown');
    expect(unknown?.textContent).to.contain('Inventory unknown');
  });

  it('keeps the owner view of an unchanged inventory on a websocket update', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        harness_inventory: copilotInventory,
      },
    ]);
    const memberView = {
      ...copilotInventory,
      entries: copilotInventory.entries.map((entry) => {
        const {
          version: _version,
          account_host: _host,
          ...rest
        } = entry as Record<string, unknown>;
        return rest;
      }),
    };
    onRunnerMessage?.({
      type: 'runner_updated',
      payload: {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        harness_inventory: memberView,
      },
    });
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('1.0.95');
  });

  it('re-reads the owner view when the inventory changes over websocket', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        harness_inventory: copilotInventory,
      },
    ]);
    const changedHash = 'sha256:' + 'b'.repeat(64);
    const ownerView = {
      ...copilotInventory,
      hash: changedHash,
      entries: [{ ...copilotInventory.entries[0], version: '1.0.96' }],
    };
    fetchStub.restore();
    const detailStub = sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(
          JSON.stringify({
            id: '11111111-1111-4111-8111-111111111111',
            name: 'laptop',
            status: 'online',
            harness_inventory: ownerView,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
    );
    const memberEntry = { ...copilotInventory.entries[0] } as Record<
      string,
      unknown
    >;
    delete memberEntry.version;
    delete memberEntry.account_host;
    onRunnerMessage?.({
      type: 'runner_updated',
      payload: {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        harness_inventory: {
          ...copilotInventory,
          hash: changedHash,
          entries: [memberEntry],
        },
      },
    });
    await waitUntil(
      () => element.shadowRoot?.textContent?.includes('1.0.96'),
      'owner view was not re-read'
    );
    expect(String(detailStub.firstCall.args[0])).to.contain(
      '/api/v1/runners/11111111-1111-4111-8111-111111111111'
    );
    expect(element.shadowRoot?.textContent).to.contain('github.com');
  });

  it('shows server presence with the last heartbeat as tooltip', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'offline',
        presence: 'asleep',
        presence_since: '2026-10-11T09:00:00Z',
        last_heartbeat: '2026-10-11T08:59:50Z',
      },
    ]);
    const badge = element.shadowRoot?.querySelector('sl-badge.presence');
    expect(badge?.textContent?.trim()).to.equal('Asleep');
    expect(badge?.getAttribute('title')).to.contain('Last heartbeat:');
    expect(badge?.getAttribute('title')).to.contain('Asleep since');
  });

  it('updates presence when the account websocket pushes a transition', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        presence: 'online',
        last_heartbeat: '2026-10-11T09:00:00Z',
      },
    ]);
    const badge = () =>
      element.shadowRoot?.querySelector('sl-badge.presence') as HTMLElement;
    expect(badge().textContent?.trim()).to.equal('Online');
    onRunnerMessage?.({
      type: 'runner_updated',
      payload: {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        presence: 'idle',
        presence_since: '2026-10-11T09:05:00Z',
        last_heartbeat: '2026-10-11T09:05:00Z',
      },
    });
    await element.updateComplete;
    expect(badge().textContent?.trim()).to.equal('Idle');
    // Idle is a state, not an outcome: neutral, never primary.
    expect(badge().getAttribute('variant')).to.equal('neutral');
  });

  it('shows a discovery rejection and retry alongside runner presence', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'laptop',
        status: 'online',
        capabilities: {
          discovery_failure: {
            reason: 'Evidence application must match a reported candidate',
            next_attempt: '2026-10-11T09:01:00Z',
          },
        },
      },
    ]);
    const row = element.shadowRoot!.querySelector('tr[data-runner-id]')!;
    expect(row.textContent).to.contain('Online');
    expect(row.textContent).to.contain('Discovery failed');
    expect(row.textContent).to.contain(
      'Evidence application must match a reported candidate'
    );
    expect(row.querySelector('time')?.dateTime).to.equal(
      '2026-10-11T09:01:00Z'
    );
  });

  it('shows the discovery schedule apart from flow placement', async () => {
    const now = Date.now();
    const iso = (minutes: number) =>
      new Date(now + minutes * 60000).toISOString();
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'sandbox',
        status: 'online',
        capabilities: {
          discovery_status: {
            result: 'reported',
            last_success: iso(-2),
            next_attempt: iso(5 * 60 + 30),
            trigger: 'session_start',
            coverage: {
              profiles: 'current',
              project_roots: 2,
              partial_kinds: [],
            },
          },
        },
      },
    ]);
    const cell = element.shadowRoot!.querySelector(
      '[data-testid="runner-discovery"]'
    )!;
    const text = cell.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Discovery scan 2m ago');
    expect(text).to.contain('Next in 6h');
    expect(text).to.contain('2 project roots');
    const title = cell.getAttribute('title')!;
    expect(title).to.contain(
      'Last scan 2m ago, at a session start · next in 6h'
    );
    expect(title).to.contain('Scanned: runner user, 2 project roots');
    expect(title).to.contain('Next attempt');
  });

  it('falls back to status when the server sends no presence', async () => {
    const element = await renderWith([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'old',
        status: 'busy',
      },
    ]);
    const badge = element.shadowRoot?.querySelector('sl-badge.presence');
    expect(badge?.textContent?.trim()).to.equal('Busy');
    expect(badge?.getAttribute('title')).to.equal('No heartbeat yet');
  });

  it('badges an ephemeral runner only while it is connected', async () => {
    fetchStub = createFetchStub([
      {
        id: '33333333-3333-4333-8333-333333333333',
        name: 'ci-gha-4242',
        labels: ['ci-gha-4242'],
        ephemeral: true,
        status: 'online',
        last_heartbeat: '2026-09-16T10:00:00Z',
      },
      {
        id: '44444444-4444-4444-8444-444444444444',
        name: 'gone-ci',
        labels: ['ci-old'],
        ephemeral: true,
        status: 'offline',
        last_heartbeat: '2026-09-16T09:00:00Z',
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading,
      'Runners view did not finish loading'
    );
    await element.updateComplete;

    const rows = Array.from(
      element.shadowRoot?.querySelectorAll('tbody tr') || []
    );
    expect(rows.length).to.equal(2);
    expect(rows[0].textContent).to.contain('ephemeral');
    // The offline row is a leftover the sweeper has not reaped yet; calling
    // it ephemeral there would advertise a runner that cannot take a job.
    expect(rows[1].textContent).to.not.contain('ephemeral');
  });

  it('empty state is one line with one command and a docs link', async () => {
    fetchStub = createFetchStub([]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('No runners registered');

    const empty = element.shadowRoot?.querySelector(
      '.empty-state'
    ) as HTMLElement;
    expect(empty).to.exist;
    // The console recipe: one centred line in a 72px box, not a hero card.
    const box = empty.getBoundingClientRect();
    expect(box.height).to.be.at.least(72);
    expect(box.height).to.be.lessThan(80);
    const style = getComputedStyle(empty);
    expect(style.justifyContent).to.equal('center');
    expect(style.flexDirection).to.equal('row');
    expect(style.boxSizing).to.equal('border-box');
    expect(style.marginTop).to.equal('0px');

    const commands = empty.querySelectorAll('.empty-command');
    expect(commands.length).to.equal(1);
    expect(commands[0].textContent).to.contain(
      'preloop runner fg --labels local'
    );
    expect(empty.querySelectorAll('sl-copy-button').length).to.equal(1);

    const docs = empty.querySelector('a.empty-docs');
    expect(docs).to.exist;
    expect(docs?.getAttribute('rel')).to.equal('noopener noreferrer');
    expect(docs?.getAttribute('target')).to.equal('_blank');
    expect(element.shadowRoot?.querySelector('sl-card')).to.not.exist;
  });

  it('updates status from a runners websocket event without a refetch', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'offline',
        last_heartbeat: '2026-08-17T10:00:00Z',
        current_execution_id: null,
        registered_by_email: 'ops@example.com',
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('Offline');

    onRunnerMessage?.({
      type: 'runner_updated',
      payload: {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        status: 'online',
        last_heartbeat: '2026-09-03T10:00:00Z',
      },
    });
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('Online');
    expect(
      fetchStub.getCalls().filter((call) => {
        const url = String(call.args[0]);
        return url.includes('/api/v1/runners');
      })
    ).to.have.lengthOf(1);
  });

  it('saves the account default runner pool', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'online',
        last_heartbeat: '2026-08-17T10:00:00Z',
        current_execution_id: null,
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const control = element.shadowRoot?.querySelector(
      'preloop-runner-pool-select'
    ) as HTMLElement;
    const select = control.shadowRoot?.querySelector('sl-select') as SlSelect;
    select.value = 'server';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some(
          (call) => String(call.args[1]?.method || '').toUpperCase() === 'PATCH'
        )
    );
    const patch = fetchStub.getCalls().find((call) => {
      const init = call.args[1] as RequestInit | undefined;
      return String(init?.method || '').toUpperCase() === 'PATCH';
    });
    expect(patch).to.exist;
    expect(String(patch?.args[0])).to.contain('/api/v1/account/details');
    expect(
      JSON.parse(String((patch?.args[1] as RequestInit).body))
    ).to.deep.equal({ default_runner_pool: 'server' });
  });

  it('shows the default pool read-only without manage_account', async () => {
    fetchStub = createFetchStub(
      [],
      { default_runner_pool: 'server' },
      { permissions: ['view_flows', 'edit_ai_models'] }
    );
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('preloop-runner-pool-select')).to
      .not.exist;
    const readonly = element.shadowRoot?.querySelector(
      '[data-testid="default-pool-readonly"]'
    );
    const jumps =
      element.shadowRoot!.querySelectorAll<HTMLElement>('.jumps sl-button');
    jumps[0].click();
    expect(
      element.shadowRoot!.activeElement?.matches('.empty-state, .table-scroll')
    ).to.equal(true);
    jumps[1].click();
    expect(element.shadowRoot!.activeElement).to.equal(readonly);
    const text = (readonly?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Default runner pool:');
    expect(text).to.contain('Preloop hosted only');
    expect(text).to.contain('needs the manage account permission');
  });

  it('shows the default pool control to an owner', async () => {
    fetchStub = createFetchStub(
      [],
      {},
      {
        permissions: [
          'view_flows',
          'edit_ai_models',
          'manage_account',
          'manage_budgets',
        ],
      }
    );
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('preloop-runner-pool-select')).to
      .exist;
    expect(
      element.shadowRoot?.querySelector('[data-testid="default-pool-readonly"]')
    ).to.not.exist;
  });

  it('keeps an offline saved default visible in the select', async () => {
    fetchStub = createFetchStub([], { default_runner_pool: 'office-mac' });
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const control = element.shadowRoot?.querySelector(
      'preloop-runner-pool-select'
    ) as HTMLElement;
    const select = control.shadowRoot?.querySelector('sl-select') as SlSelect;
    const values = Array.from(select.querySelectorAll('sl-option')).map(
      (option) => option.getAttribute('value')
    );
    expect(values).to.include('office-mac');
    expect(select.value).to.equal('office-mac');
  });

  it('saves Auto as a null account default runner pool', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'online',
        last_heartbeat: '2026-08-17T10:00:00Z',
        current_execution_id: null,
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const control = element.shadowRoot?.querySelector(
      'preloop-runner-pool-select'
    ) as HTMLElement;
    const select = control.shadowRoot?.querySelector('sl-select') as SlSelect;
    select.value = 'auto';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some(
          (call) => String(call.args[1]?.method || '').toUpperCase() === 'PATCH'
        )
    );
    const patch = fetchStub.getCalls().find((call) => {
      const init = call.args[1] as RequestInit | undefined;
      return String(init?.method || '').toUpperCase() === 'PATCH';
    });
    expect(
      JSON.parse(String((patch?.args[1] as RequestInit).body))
    ).to.deep.equal({ default_runner_pool: null });
  });

  it('restores the saved default when the PATCH fails', async () => {
    fetchStub = createFetchStub(
      [],
      { default_runner_pool: 'office-mac' },
      {
        failPatch: true,
      }
    );
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const control = element.shadowRoot?.querySelector(
      'preloop-runner-pool-select'
    ) as HTMLElement;
    const select = control.shadowRoot?.querySelector('sl-select') as SlSelect;
    expect(select.value).to.equal('office-mac');
    select.value = 'server';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() =>
      Boolean(
        element.shadowRoot?.textContent?.includes(
          'Failed to update account organization'
        )
      )
    );
    await element.updateComplete;
    const restored = control.shadowRoot?.querySelector('sl-select') as SlSelect;
    expect(restored.value).to.equal('office-mac');
  });

  it('shows running count against the runner slot ceiling', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'busy',
        last_heartbeat: '2026-08-17T10:00:00Z',
        concurrency: 2,
        reported_concurrency: 2,
        capacity: 2,
        running_count: 2,
        running_execution_ids: [
          '22222222-2222-4222-8222-222222222222',
          '33333333-3333-4333-8333-333333333333',
        ],
        current_execution_id: '22222222-2222-4222-8222-222222222222',
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const slots = element.shadowRoot?.querySelector('.slot-count');
    expect(slots?.textContent?.replace(/\s+/g, ' ').trim()).to.equal('2 / 2');
    const links = Array.from(
      element.shadowRoot?.querySelectorAll('.executions a') || []
    ).map((link) => link.getAttribute('href'));
    expect(links).to.deep.equal([
      '/console/flows/executions/22222222-2222-4222-8222-222222222222',
      '/console/flows/executions/33333333-3333-4333-8333-333333333333',
    ]);
  });

  it('edits the runner slot ceiling', async () => {
    fetchStub = createFetchStub([
      {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'online',
        last_heartbeat: '2026-08-17T10:00:00Z',
        concurrency: 2,
        capacity: 2,
        running_count: 0,
        running_execution_ids: [],
        current_execution_id: null,
      },
    ]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;

    const edit = element.shadowRoot?.querySelector(
      '.slots sl-button'
    ) as HTMLElement;
    edit.click();
    await element.updateComplete;

    const input = element.shadowRoot?.querySelector(
      '.slot-edit sl-input'
    ) as HTMLInputElement;
    input.value = '4';
    const save = element.shadowRoot?.querySelector(
      '.slot-edit sl-button'
    ) as HTMLElement;
    save.click();

    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/concurrency'))
    );
    const patch = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('/concurrency'));
    expect(String(patch?.args[0])).to.contain(
      '/api/v1/runners/11111111-1111-4111-8111-111111111111/concurrency'
    );
    expect(
      String((patch?.args[1] as RequestInit).method).toUpperCase()
    ).to.equal('PATCH');
    expect(
      JSON.parse(String((patch?.args[1] as RequestInit).body))
    ).to.deep.equal({ concurrency: 4 });
    await waitUntil(() =>
      Boolean(
        element.shadowRoot
          ?.querySelector('.slot-count')
          ?.textContent?.includes('/ 4')
      )
    );
  });

  it('shows registered-by email for a runner that arrives over websocket', async () => {
    fetchStub = createFetchStub([]);
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('No runners registered');

    onRunnerMessage?.({
      type: 'runner_updated',
      payload: {
        id: '11111111-1111-4111-8111-111111111111',
        name: 'office-mac',
        hostname: 'mac.local',
        os: 'darwin',
        arch: 'arm64',
        labels: ['local'],
        status: 'online',
        last_heartbeat: '2026-09-03T10:00:00Z',
        registered_by_email: 'ops@example.com',
      },
    });
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('office-mac');
    expect(element.shadowRoot?.textContent).to.contain('ops@example.com');
  });
  const actionRunner = {
    id: '11111111-1111-4111-8111-111111111111',
    name: 'office-mac',
    hostname: 'mac.local',
    os: 'darwin',
    arch: 'arm64',
    labels: ['local'],
    status: 'online',
    last_heartbeat: '2026-09-27T10:00:00Z',
    running_execution_ids: [],
    current_execution_id: null,
  };

  async function loadedView(): Promise<RunnersView> {
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
    return element;
  }

  function requestsMatching(
    predicate: (url: string, method: string) => boolean
  ) {
    return fetchStub
      .getCalls()
      .filter((call) =>
        predicate(
          String(call.args[0]),
          String(
            (call.args[1] as RequestInit | undefined)?.method || 'GET'
          ).toUpperCase()
        )
      );
  }

  it('deletes a runner after confirmation and drops its row', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const nativeConfirm = sinon.stub(window, 'confirm').returns(true);
    const element = await loadedView();

    (
      element.shadowRoot?.querySelector('.delete-runner') as HTMLElement
    ).click();
    const asked = await answerConfirm('Delete runner');
    expect(asked).to.contain('Delete runner office-mac?');
    expect(nativeConfirm.called, 'no native confirm').to.equal(false);
    await waitUntil(
      () => !element.shadowRoot?.textContent?.includes('office-mac'),
      'Deleted runner row did not disappear'
    );
    const deletes = requestsMatching((_url, method) => method === 'DELETE');
    expect(deletes).to.have.length(1);
    expect(String(deletes[0].args[0])).to.contain(
      '/api/v1/runners/11111111-1111-4111-8111-111111111111'
    );
    expect(String(deletes[0].args[0])).not.to.contain('force=true');
  });

  it('does nothing when the delete is not confirmed', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();

    (
      element.shadowRoot?.querySelector('.delete-runner') as HTMLElement
    ).click();
    await answerConfirm('Cancel');
    await new Promise((resolve) => setTimeout(resolve, 20));
    await element.updateComplete;
    expect(
      requestsMatching((_url, method) => method === 'DELETE')
    ).to.have.length(0);
    expect(element.shadowRoot?.textContent).to.contain('office-mac');
  });

  it('surfaces the active lease refusal and offers a force delete', async () => {
    fetchStub = createFetchStub([actionRunner], {}, { deleteConflict: true });
    const element = await loadedView();

    (
      element.shadowRoot?.querySelector('.delete-runner') as HTMLElement
    ).click();
    await answerConfirm('Delete runner');
    await waitUntil(
      () => Boolean(element.shadowRoot?.querySelector('.force-delete')),
      'Force delete was not offered'
    );
    expect(
      element.shadowRoot?.querySelector('.action-notice-text')?.textContent
    ).to.contain('Runner holds 1 active execution(s)');
    expect(element.shadowRoot?.textContent).to.contain('office-mac');

    (element.shadowRoot?.querySelector('.force-delete') as HTMLElement).click();
    const forceQuestion = await answerConfirm('Halt and delete');
    expect(forceQuestion).to.contain('Halt the executions office-mac');
    await waitUntil(
      () => !element.shadowRoot?.textContent?.includes('office-mac'),
      'Force deleted runner row did not disappear'
    );
    const forced = requestsMatching(
      (url, method) => method === 'DELETE' && url.includes('force=true')
    );
    expect(forced).to.have.length(1);
  });

  function spyOnConfirmAsks() {
    const ctor = customElements.get('confirm-dialog') as unknown as {
      prototype: { ask: (...args: unknown[]) => Promise<boolean> };
    };
    return sinon.spy(ctor.prototype, 'ask');
  }

  function actionButton(element: RunnersView, selector: string) {
    return element.shadowRoot?.querySelector(selector) as HTMLElement & {
      disabled: boolean;
    };
  }

  it('asks once and deletes once on a rapid double click', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();
    const asks = spyOnConfirmAsks();

    const remove = actionButton(element, '.delete-runner');
    remove.click();
    remove.click();
    await element.updateComplete;
    // The row is busy while its question is open: neither action can start
    // a second ask that would cancel the first.
    expect(actionButton(element, '.delete-runner').disabled).to.equal(true);
    expect(actionButton(element, '.rotate-token').disabled).to.equal(true);
    actionButton(element, '.rotate-token').click();

    await answerConfirm('Delete runner');
    await waitUntil(
      () => !element.shadowRoot?.textContent?.includes('office-mac'),
      'Deleted runner row did not disappear'
    );
    expect(asks.callCount).to.equal(1);
    expect(
      requestsMatching((_url, method) => method === 'DELETE')
    ).to.have.length(1);
    expect(
      requestsMatching(
        (url, method) => method === 'POST' && url.endsWith('/token')
      )
    ).to.have.length(0);
  });

  it('asks once and rotates once on a rapid double click', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();
    const asks = spyOnConfirmAsks();

    const rotate = actionButton(element, '.rotate-token');
    rotate.click();
    rotate.click();
    await answerConfirm('Rotate token');
    await waitUntil(
      () => Boolean(element.shadowRoot?.querySelector('.action-notice-text')),
      'Rotation notice did not appear'
    );
    expect(asks.callCount).to.equal(1);
    expect(
      requestsMatching(
        (url, method) => method === 'POST' && url.endsWith('/token')
      )
    ).to.have.length(1);
  });

  it('frees the row again when the question is cancelled', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();

    actionButton(element, '.delete-runner').click();
    await answerConfirm('Cancel');
    await waitUntil(
      () => !actionButton(element, '.delete-runner').disabled,
      'the row stayed busy after Cancel'
    );
    expect(actionButton(element, '.rotate-token').disabled).to.equal(false);
  });

  it('rotates the token without showing it', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();

    (element.shadowRoot?.querySelector('.rotate-token') as HTMLElement).click();
    await answerConfirm('Rotate token');
    await waitUntil(
      () => Boolean(element.shadowRoot?.querySelector('.action-notice-text')),
      'Rotation notice did not appear'
    );
    const rotations = requestsMatching(
      (url, method) => method === 'POST' && url.endsWith('/token')
    );
    expect(rotations).to.have.length(1);
    expect(String(rotations[0].args[0])).to.contain(
      '/api/v1/runners/11111111-1111-4111-8111-111111111111/token'
    );
    expect(element.shadowRoot?.textContent).to.contain('Token rotated');
    expect(element.shadowRoot?.textContent).not.to.contain(
      'prl_runner_example'
    );
  });

  it('removes a runner deleted elsewhere from a websocket event', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();
    expect(element.shadowRoot?.textContent).to.contain('office-mac');

    onRunnerMessage?.({
      type: 'runner_deleted',
      payload: { id: '11111111-1111-4111-8111-111111111111' },
    });
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).not.to.contain('office-mac');
  });

  it('pauses a runner and opts into untagged jobs', async () => {
    fetchStub = createFetchStub([
      {
        id: 'r',
        name: 'Laptop',
        status: 'online',
        paused: false,
        accept_untagged: false,
      },
    ]);
    const element = await fixture<RunnersView>(
      html`<runners-view></runners-view>`
    );
    await waitUntil(() =>
      Boolean(element.shadowRoot?.querySelector('.pause-runner'))
    );
    (element.shadowRoot!.querySelector('.pause-runner') as HTMLElement).click();
    await waitUntil(() =>
      element
        .shadowRoot!.querySelector('.pause-runner')!
        .textContent!.includes('Resume runner')
    );
    expect(
      (element.shadowRoot!.querySelector('.new-session') as HTMLButtonElement)
        .disabled
    ).to.equal(true);
    (
      element.shadowRoot!.querySelector('.accept-untagged') as HTMLElement
    ).click();
    await waitUntil(() =>
      element
        .shadowRoot!.querySelector('.accept-untagged')!
        .textContent!.includes('on')
    );
    const patches = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/scheduling'));
    expect(JSON.parse(patches[0].args[1]!.body as string)).to.deep.equal({
      paused: true,
    });
    expect(JSON.parse(patches[1].args[1]!.body as string)).to.deep.equal({
      accept_untagged: true,
    });
  });

  it('wraps the runners table in a horizontal scroll box', async () => {
    fetchStub = createFetchStub([actionRunner]);
    const element = await loadedView();
    const table = element.shadowRoot?.querySelector('table');
    expect(table?.parentElement?.classList.contains('table-scroll')).to.equal(
      true
    );
    expect(getComputedStyle(table!.parentElement!).overflowX).to.equal('auto');
  });

  it('shows a load failure as a danger alert with Try again', async () => {
    let fail = true;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        const json = (data: unknown, status = 200) =>
          new Response(JSON.stringify(data), {
            status,
            headers: { 'Content-Type': 'application/json' },
          });
        if (url.includes('/api/v1/runners')) {
          return fail
            ? json({ detail: 'Service unavailable' }, 503)
            : json([actionRunner]);
        }
        return json({ id: 'acct-1', default_runner_pool: null });
      });
    const element = (await fixture(
      html`<runners-view></runners-view>`
    )) as RunnersView;
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading,
      'Runners view did not finish loading'
    );
    await element.updateComplete;

    const alert = element.shadowRoot?.querySelector('sl-alert.load-error');
    expect(alert?.getAttribute('variant')).to.equal('danger');
    expect(alert?.textContent).to.contain('Could not load runners');

    fail = false;
    const retry = alert!.querySelector('sl-button') as HTMLElement;
    expect(retry.textContent?.trim()).to.equal('Try again');
    retry.click();
    await waitUntil(
      () => element.shadowRoot?.textContent?.includes('office-mac'),
      'Runners did not load after Try again'
    );
  });
});
