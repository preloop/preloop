import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { setConsoleSession } from '../../../console-session';
import { ConsoleReadCache } from '../../../console-read-cache';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../../utils/console-preferences';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import './api-key-view';
import type { ApiKeyView } from './api-key-view';
import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';

describe('ApiKeyView', () => {
  let fetchStub: sinon.SinonStub;
  let wsSendStub: sinon.SinonStub;
  let wsSubscribeStub: sinon.SinonStub;
  let wsStateStub: sinon.SinonStub;

  function json(data: unknown, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  const MODELS = [
    {
      id: 'model-a',
      name: 'Model A',
      provider_name: 'openai',
      model_identifier: 'model-a',
    },
    {
      id: 'model-b',
      name: 'Model B',
      provider_name: 'anthropic',
      model_identifier: 'model-b',
    },
  ];

  function createFetchStub(
    opts: {
      keyFails?: boolean;
      key?: Record<string, unknown>;
      allowedModels?: string[];
      models?: unknown[];
    } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (url.includes('/agents/connections?')) {
          if (opts.keyFails) return json({}, 403);
          const key = opts.key ?? {};
          const state =
            key.activity_status ?? (key.expires_at ? 'expired' : 'active');
          return json(
            url.includes('count=true')
              ? { can_manage: true }
              : {
                  items: [
                    {
                      id: 'key:key-1',
                      kind: 'key',
                      state,
                      user_id: 'self',
                      agent_id:
                        key.managed_agent_id ?? key.runtime_principal_id,
                    },
                  ],
                }
          );
        }

        if (/\/api\/v1\/auth\/api-keys\/key-1$/.test(url) && method === 'GET') {
          if (opts.keyFails) {
            return json({ detail: 'boom' }, 500);
          }
          return json({
            id: 'key-1',
            name: 'Production Key',
            created_at: '2026-03-01T00:00:00Z',
            expires_at: null,
            last_used_at: '2026-03-02T00:00:00Z',
            ...opts.key,
          });
        }

        if (
          url.includes('/api/v1/auth/api-keys/key-1/governance') &&
          method === 'PUT'
        ) {
          return json({
            subject_type: 'api_keys',
            subject_id: 'key-1',
            config: JSON.parse(String(init?.body || '{}')),
          });
        }

        if (url.includes('/api/v1/auth/api-keys/key-1/governance')) {
          return json({
            subject_type: 'api_keys',
            subject_id: 'key-1',
            config: {
              allowed_models: opts.allowedModels ?? [],
              tool_rules: {},
            },
          });
        }

        if (url.includes('/api/v1/auth/api-keys/key-1/gateway-usage/summary')) {
          return json({
            estimated_cost: 1.23,
            total_requests: 4,
            usage_by_model: [],
            usage_by_session: [],
          });
        }

        if (url.endsWith('/api/v1/tools')) return json([]);
        if (url.endsWith('/api/v1/mcp-servers')) return json([]);
        if (url.endsWith('/api/v1/approval-routes?include_generated=false'))
          return json([]);
        if (url.endsWith('/api/v1/ai-models')) return json(opts.models ?? []);
        if (url.includes('/api/v1/features')) return json({ features: {} });

        return json({ detail: `Unhandled: ${method} ${url}` }, 200);
      });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    wsSendStub = sinon.stub(unifiedWebSocketManager, 'send').returns(true);
    wsSubscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .returns(() => {});
    wsStateStub = sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .returns(() => {});
  });

  afterEach(() => {
    fetchStub?.restore();
    wsSendStub.restore();
    wsSubscribeStub.restore();
    wsStateStub.restore();
    localStorage.clear();
    resetConfirmDialogForTests();
  });

  it('opens the assignment link without loading creator-only key data', async () => {
    const url = location.href;
    try {
      history.replaceState({}, '', '?assign=reports');
      fetchStub = createFetchStub();
      fetchStub
        .withArgs(sinon.match(/upstream-connections/))
        .callsFake(async () => json([]));
      const el = await fixture<ApiKeyView>(
        html`<api-key-view
          .location=${{ params: { keyId: 'key-1' } }}
        ></api-key-view>`
      );
      await waitUntil(
        () => !!el.shadowRoot!.querySelector('upstream-connections')
      );
      expect(
        fetchStub
          .getCalls()
          .some((c) => String(c.args[0]).includes('/auth/api-keys/'))
      ).to.be.false;
    } finally {
      history.replaceState({}, '', url);
    }
  });

  async function mount(): Promise<ApiKeyView> {
    const element = (await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'key-1' } }}
      ></api-key-view>`
    )) as ApiKeyView;
    await waitUntil(
      () => !(element as any).loading,
      'API key view did not finish loading'
    );
    await element.updateComplete;
    return element;
  }

  function governancePuts(): Array<{ allowed_models: string[] }> {
    return fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes('/governance') &&
          call.args[1]?.method === 'PUT'
      )
      .map((call) => JSON.parse(String(call.args[1].body)));
  }

  function checkbox(element: ApiKeyView, name: string): any {
    return [...element.shadowRoot!.querySelectorAll('sl-checkbox')].find(
      (box) => box.textContent?.trim() === name
    );
  }

  async function toggle(target: any, checked: boolean) {
    target.checked = checked;
    target.dispatchEvent(new Event('sl-change', { bubbles: true }));
  }

  async function answerConfirm(confirm: boolean) {
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    const dialog = document.querySelector('confirm-dialog')!.shadowRoot!;
    const buttons = dialog.querySelectorAll('sl-button[slot="footer"]');
    (
      (confirm
        ? dialog.querySelector('[data-testid="confirm-dialog-confirm"]')
        : buttons[0]) as HTMLElement
    ).click();
  }

  it('shows the loading spinner when no key id is provided', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<api-key-view></api-key-view>`
    )) as ApiKeyView;
    await element.updateComplete;

    // Without a keyId, loadData is never called, so loading stays true.
    expect((element as any).loading).to.be.true;
    expect(element.shadowRoot?.querySelector('sl-spinner')).to.exist;
  });

  it('shows a missing key assignment even when the administrator is connected', async () => {
    fetchStub = createFetchStub();
    const path = '/api/v1/upstream-connections';
    fetchStub.withArgs(path).callsFake(async () =>
      json([
        {
          server_id: 'calendar',
          name: 'Calendar',
          auth_type: 'oauth',
          state: 'connected',
          can_administer: true,
        },
      ])
    );
    fetchStub
      .withArgs(path + '/calendar/members')
      .callsFake(async () => json([]));
    fetchStub
      .withArgs(path + '/calendar/assignments/key/key-1')
      .callsFake(async () => json({ mode: 'unassigned' }));
    const el = await mount();
    const panel = el.shadowRoot!.querySelector(
      'upstream-connections'
    )!.shadowRoot!;
    await waitUntil(() => !!panel.querySelector('sl-button'));
    expect(panel.textContent).to.contain('No connection assigned');
    expect(panel.textContent).to.contain('Use own connection');
    expect(panel.textContent).to.contain('Assign member');
  });

  for (const enabled of [false, true])
    describe((enabled ? 'New' : 'Classic') + ' provider binding', () => {
      const base = '/api/v1/upstream-connections';
      let original: string;
      let cache: ConsoleReadCache;
      beforeEach(() => {
        original = location.href;
        history.replaceState({}, '', '?assign=calendar');
        cache = new ConsoleReadCache({
          person: 'self',
          effectivePerson: 'self',
          account: 'account',
          scope: 'own',
          accessRevision: 'one',
        });
        setConsoleSession({
          enabled,
          cache,
          permissions: ['manage_account', 'view_agents'],
        });
        setNewConsoleForTest(enabled);
      });
      afterEach(() => {
        setConsoleSession(null);
        resetConsolePreferencesForTest();
        history.replaceState({}, '', original);
      });
      function connections(mode: string): void {
        fetchStub.withArgs(base + '?server_id=calendar').callsFake(async () =>
          json([
            {
              server_id: 'calendar',
              name: 'Calendar',
              auth_type: 'oauth',
              can_administer: true,
              state: 'connected',
            },
          ])
        );
        fetchStub
          .withArgs(base + '/calendar/members')
          .callsFake(async () =>
            json([
              { user_id: 'self', username: 'Member A', state: 'disconnected' },
            ])
          );
        fetchStub
          .withArgs(sinon.match(/\/assignments\//))
          .callsFake(async () => json({ mode, user_id: 'self' }));
        fetchStub
          .withArgs(sinon.match(/\/agents\/worker\?/))
          .callsFake(async () =>
            json({
              agent: {
                id: 'worker',
                owner_user_id: 'self',
                lifecycle_state: 'active',
              },
            })
          );
      }
      const assignments = (): string[] =>
        fetchStub
          .getCalls()
          .map((c) => String(c.args[0]))
          .filter((s) => s.includes('/assignments/'));
      for (const binding of [
        { managed_agent_id: 'worker' },
        {
          runtime_principal_type: 'managed_agent',
          runtime_principal_id: 'worker',
        },
      ])
        it(
          'uses the agent once for ' +
            Object.keys(binding)[0] +
            ' and forgets it on scope loss',
          async () => {
            fetchStub = createFetchStub({ key: binding });
            connections('unassigned');
            const el = await mount();
            const panel = el.shadowRoot!.querySelector('upstream-connections')!;
            await waitUntil(
              () => !!panel.shadowRoot!.querySelector('sl-button')
            );
            expect(assignments()).to.deep.equal([
              base + '/calendar/assignments/agent/worker',
            ]);
            expect(panel.shadowRoot!.activeElement).to.have.attribute(
              'data-server',
              'calendar'
            );
            panel.shadowRoot!.querySelector('sl-button')!.click();
            await waitUntil(() => !!panel.shadowRoot!.querySelector('form'));
            cache.dispose();
            await el.updateComplete;
            expect(el.shadowRoot!.querySelector('upstream-connections')).to.be
              .null;
          }
        );
      it('requires a new decision when a returning key now uses an agent grant', async () => {
        fetchStub = createFetchStub({ key: { managed_agent_id: 'worker' } });
        connections('service');
        fetchStub
          .withArgs(base + '/calendar/assignments/agent/worker')
          .callsFake(async () =>
            json({
              mode: 'service',
              id: 'binding',
              agent_id: 'worker',
              state: 'reconnect_required',
              sign_in_error: 'expired',
            })
          );
        const el = await mount();
        const panel = el.shadowRoot!.querySelector(
          'upstream-connections'
        )!.shadowRoot!;
        await waitUntil(() =>
          panel.textContent?.includes('Review agent sign-in')
        );
        expect(panel.textContent).not.to.contain('Retry');
        panel.querySelector('sl-button')!.click();
        await waitUntil(() => panel.textContent?.includes('Retry'));
        expect(panel.activeElement).to.have.attribute('data-service-sign-in');
        expect(
          fetchStub
            .getCalls()
            .filter(({ args }) =>
              String(args[0]).includes('upstream-connections')
            )
            .every(({ args }) => args[1]?.method === 'GET')
        ).to.be.true;
      });
      it('keeps a marked personal binding read-only even on an assignment link', async () => {
        fetchStub = createFetchStub();
        connections('personal');
        const el = await mount();
        const panel = el.shadowRoot!.querySelector(
          'upstream-connections'
        )!.shadowRoot!;
        await waitUntil(() =>
          panel.textContent?.includes('Signed-in member’s own connection')
        );
        expect(panel.querySelector('sl-button,form')).to.be.null;
        expect(panel.activeElement).to.be.null;
        expect(panel.querySelector('a')?.getAttribute('href')).to.equal(
          '/console/tools?connect=calendar'
        );
      });
      for (const key of [
        { expires_at: '2000-01-01T00:00:00' },
        { activity_status: 'revoked' },
      ])
        it('withholds assignments for ' + Object.keys(key)[0], async () => {
          fetchStub = createFetchStub({ key });
          connections('unassigned');
          const el = await mount();
          expect(el.shadowRoot!.querySelector('upstream-connections')).to.be
            .null;
          expect(assignments()).to.be.empty;
        });
      it('removes controls on a refused key refresh', async () => {
        const options = { keyFails: false };
        fetchStub = createFetchStub(options);
        connections('unassigned');
        const el = await mount();
        const panel = el.shadowRoot!.querySelector(
          'upstream-connections'
        )!.shadowRoot!;
        await waitUntil(() => !!panel.querySelector('sl-button'));
        options.keyFails = true;
        const load = el.loadData();
        await el.updateComplete;
        expect(el.shadowRoot!.querySelector('upstream-connections')).to.be.null;
        await load;
        await el.updateComplete;
        expect(el.shadowRoot!.querySelector('upstream-connections, a')).to.be
          .null;
      });
      it('recovers another owner’s visible key only through confirmed management', async () => {
        fetchStub = createFetchStub({ keyFails: true });
        connections('unassigned');
        fetchStub
          .withArgs(sinon.match(/agents\/connections\?/))
          .callsFake(async (url: string) =>
            json(
              url.includes('count=true')
                ? { can_manage: true }
                : {
                    items: [
                      {
                        id: 'key:key-1',
                        kind: 'key',
                        state: 'active',
                        user_id: 'other',
                        agent_id: 'worker',
                      },
                    ],
                  }
            )
          );
        const el = await mount();
        if (enabled)
          expect(
            el.shadowRoot!.querySelector('a')?.getAttribute('href')
          ).to.equal(
            '/console/agents/connections?identify=key%3Akey-1&assign=calendar'
          );
        else {
          await waitUntil(() => assignments().length === 1);
          expect(assignments()[0]).to.equal(
            base + '/calendar/assignments/agent/worker'
          );
        }
        expect(el.shadowRoot!.querySelector('tools-editor-component')).to.be
          .null;
      });
    });
  it('uses only the bound agent for a managed key', async () => {
    fetchStub = createFetchStub({ key: { managed_agent_id: 'agent' } });
    const el = await mount();
    const panel = el.shadowRoot!.querySelector('upstream-connections')!;
    expect(panel).to.have.property('principalId', 'agent');
    expect(panel).to.have.property('kind', 'agent');
    expect(panel).to.have.property('sourceKey', 'key-1');
  });

  for (const key of [
    { scopes: ['mcp:read'] },
    { activity_status: 'revoked' },
    { expires_at: '2000-01-01T00:00:00Z' },
    { runtime_principal_type: 'managed_agent' },
    {
      runtime_principal_type: 'managed_agent',
      runtime_principal_id: 'one',
      managed_agent_id: 'two',
    },
  ]) {
    it(`does not offer an assignment for ${Object.keys(key)[0]}`, async () => {
      fetchStub = createFetchStub({ key });
      const el = await mount();
      expect(el.shadowRoot!.querySelector('upstream-connections')).to.be.null;
    });
  }

  it('loads and renders API key details', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'key-1' } }}
      ></api-key-view>`
    )) as ApiKeyView;

    await waitUntil(
      () => !(element as any).loading,
      'API key view did not finish loading'
    );
    await element.updateComplete;

    expect((element as any).apiKey?.name).to.equal('Production Key');
    const header = element.shadowRoot?.querySelector('view-header');
    expect((header as any)?.headerText).to.equal('Production Key');
    expect(header?.shadowRoot?.querySelector('h1')?.textContent).to.contain(
      'Production Key'
    );
    expect(element.shadowRoot?.textContent).to.contain('Active');
  });

  it('names an auto-created flow key by run and shows the full id in meta', async () => {
    fetchStub = createFetchStub({
      key: { name: 'Flow Execution 9910dacd-4297-4bb0-9f1e-0a1b2c3d4e5f' },
    });
    const element = (await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'key-1' } }}
      ></api-key-view>`
    )) as ApiKeyView;
    await waitUntil(() => !(element as any).loading);
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect((header as any)?.headerText).to.equal('Flow run 9910dacd');
    const meta = header?.querySelector('[slot="meta"]');
    expect(meta?.textContent).to.contain(
      '9910dacd-4297-4bb0-9f1e-0a1b2c3d4e5f'
    );
  });

  it('keeps revocation outside edits and cancels without deleting', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'key-1' } }}
      ></api-key-view>`
    )) as ApiKeyView;

    await waitUntil(
      () => !(element as any).loading,
      'API key view did not finish loading'
    );
    await element.updateComplete;

    const back = element.shadowRoot?.querySelector(
      'view-header [slot="top"] sl-button'
    );
    expect(back, 'back link is rendered').to.exist;
    expect(back?.getAttribute('href')).to.equal('/console/settings/api-keys');
    expect(back?.textContent?.trim()).to.contain('Back to API keys');

    const revoke = element.shadowRoot?.querySelector(
      '.revocation sl-button[variant="danger"]'
    );
    expect(revoke, 'Revoke button is rendered').to.exist;
    expect(revoke?.hasAttribute('outline')).to.be.true;
    expect(revoke?.textContent?.trim()).to.contain('Revoke key');
    expect(revoke?.closest('view-header, .layout')).to.equal(null);
    (revoke as HTMLElement).click();
    expect(await answerConfirmDialog(false)).to.contain(
      'This cannot be undone'
    );
    expect(
      fetchStub.getCalls().some((call) => call.args[1]?.method === 'DELETE')
    ).to.equal(false);
  });

  it('renders an error state when the key fails to load', async () => {
    fetchStub = createFetchStub({ keyFails: true });
    const element = (await fixture(
      html`<api-key-view
        .location=${{ params: { keyId: 'key-1' } }}
      ></api-key-view>`
    )) as ApiKeyView;

    await waitUntil(
      () => !(element as any).loading,
      'API key view did not finish loading'
    );
    await element.updateComplete;

    expect((element as any).error).to.be.a('string');
    expect(element.shadowRoot?.textContent).to.contain('Error loading API key');
  });

  it('shows a revoked key as revoked and offers no Revoke action', async () => {
    fetchStub = createFetchStub({ key: { activity_status: 'revoked' } });
    const element = await mount();
    const status = element.shadowRoot!.querySelector('.details-grid sl-badge');
    expect(status?.textContent?.trim()).to.equal('Revoked');
    expect(status?.getAttribute('variant')).to.equal('danger');
    expect(
      element.shadowRoot!.querySelector(
        '.revocation sl-button[variant="danger"]'
      )
    ).to.not.exist;
    expect(element.shadowRoot!.textContent).to.contain('This key was revoked');
  });

  it('labels the spend range in words and names the range picker', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    expect(element.shadowRoot!.textContent).to.contain('Spend (all time)');
    const select = element.shadowRoot!.querySelector(
      'select.range-select'
    ) as HTMLSelectElement;
    expect(select.getAttribute('aria-label')).to.equal('Spend time range');
  });

  describe('model allowlist', () => {
    it('shows an unrestricted key honestly, with the checkboxes locked', async () => {
      fetchStub = createFetchStub({ models: MODELS });
      const element = await mount();
      const restrict = element.shadowRoot!.querySelector(
        'sl-switch.restrict-switch'
      ) as any;
      expect(restrict.checked).to.equal(false);
      expect(element.shadowRoot!.textContent).to.contain(
        'This key can call any model on the account.'
      );
      const box = checkbox(element, 'Model A');
      expect(box.checked).to.equal(true);
      expect(box.disabled).to.equal(true);
    });

    it('restricts to the first model picked after switching restriction on', async () => {
      fetchStub = createFetchStub({ models: MODELS });
      const element = await mount();
      const restrict = element.shadowRoot!.querySelector(
        'sl-switch.restrict-switch'
      ) as any;
      await toggle(restrict, true);
      await element.updateComplete;
      expect(governancePuts()).to.have.length(0);
      const box = checkbox(element, 'Model B');
      expect(box.checked).to.equal(false);
      expect(box.disabled).to.equal(false);
      await toggle(box, true);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal([
        'anthropic/model-b',
      ]);
    });

    it('stores the configured gateway alias after a display-name rename', async () => {
      const renamed = {
        ...MODELS[1],
        name: 'Renamed display label',
        meta_data: { gateway: { model_alias: 'team/stable-model' } },
      };
      fetchStub = createFetchStub({
        models: [MODELS[0], renamed],
        allowedModels: ['openai/model-a'],
      });
      const element = await mount();
      await toggle(checkbox(element, 'Renamed display label'), true);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal([
        'openai/model-a',
        'team/stable-model',
      ]);
    });

    it('refuses to empty the list by unchecking the last model', async () => {
      fetchStub = createFetchStub({
        models: MODELS,
        allowedModels: ['Model A'],
      });
      const element = await mount();
      const box = checkbox(element, 'Model A');
      expect(box.checked).to.equal(true);
      await toggle(box, false);
      await element.updateComplete;
      expect(box.checked).to.equal(true);
      expect(governancePuts()).to.have.length(0);
      expect(
        element.shadowRoot!.querySelector('.allowlist-warning')?.textContent
      ).to.contain('Keep at least one model selected');
    });

    it('ticks entries stored as gateway aliases', async () => {
      fetchStub = createFetchStub({
        models: MODELS,
        allowedModels: ['anthropic/model-b'],
      });
      const element = await mount();
      expect(checkbox(element, 'Model B').checked).to.equal(true);
      expect(checkbox(element, 'Model A').checked).to.equal(false);
    });

    const ALIASED_MODELS = [
      ...MODELS,
      {
        id: 'c3d2e1f0-0000-4000-8000-00000000000c',
        name: 'Model C',
        provider_name: 'openai',
        model_identifier: 'model-c-upstream',
        meta_data: { gateway: { enabled: true, model_alias: 'team/model-c' } },
      },
    ];

    it('ticks an entry stored as a bare model_identifier, and unchecking removes it', async () => {
      fetchStub = createFetchStub({
        models: ALIASED_MODELS,
        allowedModels: ['model-c-upstream', 'Model A'],
      });
      const element = await mount();
      const box = checkbox(element, 'Model C');
      expect(box.checked).to.equal(true);
      await toggle(box, false);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal(['Model A']);
    });

    it('ticks an entry stored as the configured gateway alias, and unchecking removes it', async () => {
      fetchStub = createFetchStub({
        models: ALIASED_MODELS,
        allowedModels: ['Model A', 'team/model-c'],
      });
      const element = await mount();
      const box = checkbox(element, 'Model C');
      expect(box.checked).to.equal(true);
      expect(checkbox(element, 'Model B').checked).to.equal(false);
      await toggle(box, false);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal(['Model A']);
    });

    it('keeps another provider allowed when unchecking a shared bare identifier', async () => {
      fetchStub = createFetchStub({
        models: [
          ...MODELS,
          {
            id: 'id-vendor-b',
            name: 'Vendor B',
            provider_name: 'vendor',
            model_identifier: 'model-b',
          },
        ],
        allowedModels: ['model-b'],
      });
      const element = await mount();
      expect(checkbox(element, 'Model B').checked).to.equal(true);
      expect(checkbox(element, 'Vendor B').checked).to.equal(true);
      await toggle(checkbox(element, 'Model B'), false);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal([
        'vendor/model-b',
      ]);
    });

    it('ticks an entry stored as the bare tail of the configured alias', async () => {
      fetchStub = createFetchStub({
        models: ALIASED_MODELS,
        allowedModels: ['model-c'],
      });
      const element = await mount();
      expect(checkbox(element, 'Model C').checked).to.equal(true);
      expect(checkbox(element, 'Model A').checked).to.equal(false);
    });

    it('asks before turning restriction off, and keeps the list on cancel', async () => {
      fetchStub = createFetchStub({
        models: MODELS,
        allowedModels: ['Model A'],
      });
      const element = await mount();
      const restrict = element.shadowRoot!.querySelector(
        'sl-switch.restrict-switch'
      ) as any;
      await toggle(restrict, false);
      await answerConfirm(false);
      await waitUntil(() => restrict.checked === true);
      expect(governancePuts()).to.have.length(0);

      await toggle(restrict, false);
      await answerConfirm(true);
      await waitUntil(() => governancePuts().length === 1);
      expect(governancePuts()[0].allowed_models).to.deep.equal([]);
    });
  });

  it('shows spend in dollars and cents, with the exact amount on hover', async () => {
    fetchStub = createFetchStub();
    const element = await mount();
    const total = element.shadowRoot!.querySelector('.spend-total')!;
    expect(total.textContent?.trim()).to.equal('$1.23');
    expect(total.getAttribute('title')).to.equal('$1.23');
  });

  it('names the start of the key, never a piece of its record id', async () => {
    setNewConsoleForTest(true);
    for (const [prefix, shown] of [
      ['Ab3dEf6hIj9k', true],
      [null, false],
    ] as const) {
      fetchStub?.restore();
      fetchStub = createFetchStub({
        key: { key_prefix: prefix },
      });
      const element = await mount();
      const text = element.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(text.includes('The key starts with Ab3dEf6hIj9k')).to.equal(shown);
      expect(text).not.to.include('…key-1');
      element.remove();
    }
  });
});

describe('scoped rule save settlement', () => {
  afterEach(() => sinon.restore());
  it('retains the scoped rules and rejects the dialog on a failed persistence', async () => {
    const el = await fixture<ApiKeyView>(html`<api-key-view></api-key-view>`);
    const view = el as any;
    const previous = { read_file: [] };
    view.scopedToolRules = previous;
    sinon
      .stub(view, 'handleGovernanceUpdate')
      .rejects(new Error('Invalid scoped rule'));
    const resolve = sinon.spy();
    const reject = sinon.spy();
    await view.saveScopedToolRule(
      'read_file',
      null,
      { action: 'deny' },
      { resolve, reject }
    );
    expect(resolve.called).to.equal(false);
    expect(reject.firstCall.args[0]).to.equal('Invalid scoped rule');
    expect(view.scopedToolRules).to.equal(previous);
  });
});
