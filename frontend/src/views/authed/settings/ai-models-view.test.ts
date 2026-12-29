import { invalidateApiCaches } from '../../../api';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../../utils/console-snapshot';
import { formatUsd } from '../../../utils/money';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import './ai-models-view';
import {
  filterModels,
  isGatewayEnabled,
  type AIModelsView,
} from './ai-models-view';
import type { AIModel } from '../../../types';
import type { AddAIModelModal } from '../../../components/add-ai-model-modal';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { answerConfirmDialog } from '../../../utils/test-confirm-dialog';
import { bulkActionButton, bulkCountText } from '../../../utils/test-bulk-bar';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import { reachMenu } from '../../../test-helpers/reach-menu';

describe('AIModelsView', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let overviewGate: Promise<void> | null;
  let catalogueGate: Promise<void> | null;
  let accountId: string;
  let permissions: string[] | null;
  let spend: number | null;
  let unpricedRequests: number;
  let withheld: boolean | undefined;

  beforeEach(() => {
    overviewGate = catalogueGate = null;
    accountId = 'models-account';
    permissions = null;
    spend = 12.34;
    unpricedRequests = 0;
    withheld = undefined;
    localStorage.removeItem('preloop.models.view_mode');
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/auth/users/me')) {
        return new Response(
          JSON.stringify({
            id: 'models-reader',
            account_id: accountId,
            permissions,
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url === '/api/v1/ai-models?include_executor_eligibility=false') {
        if (catalogueGate) await catalogueGate;
        return new Response(
          JSON.stringify([
            {
              id: 'model-1',
              name: 'Claude Sonnet Primary',
              provider_name: 'Anthropic',
              model_identifier: 'claude-sonnet-4',
              meta_data: {
                gateway: {
                  enabled: true,
                  model_alias: 'preloop/anthropic/claude-sonnet-4',
                },
                managed_agent_display_name: 'Mini Claw',
              },
              is_default: true,
              created_at: '2026-03-01T10:00:00Z',
              updated_at: '2026-03-09T18:30:00Z',
            },
          ]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.startsWith('/api/v1/ai-models/overview')) {
        if (overviewGate) await overviewGate;
        return new Response(
          JSON.stringify({
            period_start: '2026-02-09T00:00:00Z',
            period_end: '2026-03-09T23:59:59Z',
            cost_withheld: withheld,
            prior_period_estimated_cost: url.includes(
              'include_prior_period=true'
            )
              ? 1.25
              : null,
            models: [
              {
                ai_model_id: 'model-1',
                model_name: 'Claude Sonnet Primary',
                provider_name: 'Anthropic',
                model_identifier: 'claude-sonnet-4',
                model_alias: 'preloop/anthropic/claude-sonnet-4',
                is_default: true,
                total_requests: 42,
                successful_requests: 40,
                failed_requests: 2,
                token_usage: {
                  prompt_tokens: 1200,
                  completion_tokens: 800,
                  total_tokens: 2000,
                },
                estimated_cost: spend,
                unpriced_request_count: unpricedRequests,
                active_session_count: 3,
                last_request_at: '2026-03-09T18:30:00Z',
                pricing_source: 'override',
              },
            ],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response(
        JSON.stringify({ detail: `Unhandled request: ${url}` }),
        {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        }
      );
    });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.removeItem('preloop.models.view_mode');
    localStorage.clear();
  });

  for (const choice of ['off', 'unset']) {
    it(`respects the current profile on an old ${choice} reply`, async () => {
      if (choice === 'off') setNewConsoleForTest(false);
      try {
        permissions = ['view_ai_models'];
        const el = await fixture<AIModelsView>(
          html`<ai-models-view></ai-models-view>`
        );
        await waitUntil(() => el['usageReady']);
        await el.updateComplete;
        expect(el['fleetRequestCount']).to.equal(42);
        expect(el['fleetSpend']).to.equal(null);
        expect(el['priorFleetSpend']).to.equal(null);
        expect(el.shadowRoot!.textContent).to.contain('Spend withheld');
        expect(el.shadowRoot!.innerHTML).not.to.contain('$12.34');
        expect(el.shadowRoot!.innerHTML).not.to.contain('$0.00');
      } finally {
        resetConsolePreferencesForTest();
      }
    });
  }

  it('omits legacy spend totals and deltas for partially priced traffic', async () => {
    unpricedRequests = 1;
    const el = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => el['usageReady']);
    await el.updateComplete;
    expect(el['fleetRequestCount']).to.equal(42);
    expect(el['fleetSpend']).to.equal(null);
    expect(el['fleetSpendDelta']).to.equal(null);
    expect(el.shadowRoot!.textContent).to.contain('Spend unavailable');
    expect(el.shadowRoot!.innerHTML).not.to.contain('$12.34');
  });

  it('imports counters only and retires both usage formats on denial', async () => {
    const scope = await getConsoleSnapshotScope(['view_ai_models']);
    const old = 'models:v1:usage:30d';
    const current = 'models:v2:usage:30d';
    const previous = [
      { ai_model_id: 'model-1', estimated_cost: 9, total_requests: 7 },
    ];
    writeConsoleSnapshot(scope, old, previous);
    let release!: () => void;
    overviewGate = new Promise((resolve) => (release = resolve));
    let refuse!: () => void;
    const denied = new Promise<void>((resolve) => (refuse = resolve));
    fetchStub.withArgs(sinon.match(/ai-models\?/)).callsFake(async () => {
      await denied;
      return Response.json({}, { status: 403 });
    });
    const el = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => el['usageFromSnapshot']);
    try {
      expect(el['fleetRequestCount']).to.equal(7);
      expect(el['fleetSpend']).to.be.null;
      expect(readConsoleSnapshot(scope, old)).to.be.null;
      expect(readConsoleSnapshot(scope, current)).to.deep.equal([
        { ...previous[0], estimated_cost: null },
      ]);
      writeConsoleSnapshot(scope, old, previous);
      refuse();
      await waitUntil(() => !!el['error']);
      expect(el['modelOverview'].size).to.equal(0);
    } finally {
      refuse();
      release();
    }
    await waitUntil(() => !el['refreshInFlight']);
    expect(el['modelOverview'].size).to.equal(0);
    for (const key of [old, current, 'models:v1:catalogue'])
      expect(readConsoleSnapshot(scope, key)).to.be.null;
  });

  it('forgets saved spend and the prior window after an independent veto', async () => {
    permissions = ['view_ai_models', 'view_cost'];
    const el = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => el['priorFleetSpend'] === 1.25);
    expect(el['fleetSpend']).to.equal(12.34);
    const key = Object.keys(localStorage).find((key) =>
      key.endsWith('models:v2:usage:30d')
    )!;
    expect(localStorage.getItem(key)).not.to.contain('12.34');
    withheld = true;
    await el.fetchModels({ preserveLoadingState: true });
    await el.updateComplete;
    expect(el['priorFleetSpend']).to.equal(null);
    expect(el['fleetSpendDelta']).to.equal(null);
    expect(el.shadowRoot!.innerHTML).not.to.contain('$12.34');
    withheld = false;
    spend = null;
    await el.fetchModels();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain('Spend unavailable');
    expect(el.shadowRoot!.innerHTML).not.to.contain('$0.00');
    spend = 0;
    await el.fetchModels();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain('$0.00');
    permissions = ['view_ai_models'];
    invalidateApiCaches('refresh');
    await waitUntil(() => !el['refreshInFlight']);
    expect(el['fleetSpend']).to.equal(null);
  });

  it('shows catalogue rows before analytics on the first visit', async () => {
    let release!: () => void;
    overviewGate = new Promise((resolve) => (release = resolve));
    try {
      const element = await fixture<AIModelsView>(
        html`<ai-models-view></ai-models-view>`
      );
      await waitUntil(() => element.modelTable.rows.length > 0);
      expect(element.modelTable.rows[0].name).to.equal('Claude Sonnet Primary');
      expect(
        element.shadowRoot!.querySelector('[data-testid="models-refresh"]')!
          .textContent
      ).to.contain('Refreshing model data');
      expect(element['modelOverview'].size).to.equal(0);
      expect(element['getPricingSourceLabel']('model-1')).to.equal('—');
      release();
      await waitUntil(() => element['modelOverview'].size > 0);
    } finally {
      release();
    }
  });

  it('restores saved model rows and usage while both live reads are held', async () => {
    const first = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() =>
      Object.keys(localStorage).some((key) =>
        key.endsWith('models:v2:usage:30d')
      )
    );
    first.remove();
    let release!: () => void;
    catalogueGate = overviewGate = new Promise(
      (resolve) => (release = resolve)
    );
    let reopened: AIModelsView | undefined;
    try {
      const element = await fixture<AIModelsView>(
        html`<ai-models-view></ai-models-view>`
      );
      reopened = element;
      await waitUntil(
        () =>
          element.modelTable.rows.length > 0 &&
          element['modelOverview'].size > 0
      );
      expect(
        element.shadowRoot!.querySelector('[data-testid="models-refresh"]')!
          .textContent
      ).to.contain('Showing saved models');
      expect(element['catalogueFromSnapshot']).to.be.true;
      release();
      await waitUntil(
        () =>
          element.shadowRoot!.querySelector(
            '[data-testid="models-refresh"]'
          ) === null
      );
    } finally {
      reopened?.remove();
      release();
    }
  });

  it('keeps the list stationary while realtime data is in flight', async () => {
    const element = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => !element['refreshInFlight']);
    await element.updateComplete;
    const root = element.shadowRoot!;
    const rowTop = () =>
      root.querySelector('a.model-link')!.getBoundingClientRect().top;
    const before = rowTop();
    let release!: () => void;
    catalogueGate = overviewGate = new Promise(
      (resolve) => (release = resolve)
    );
    const refresh = element.fetchModels({ preserveLoadingState: true });
    try {
      await element.updateComplete;
      expect(element['refreshInFlight']).to.be.true;
      expect(rowTop()).to.equal(before);
      expect(root.querySelector('sl-spinner, [data-testid="models-refresh"]'))
        .to.be.null;
    } finally {
      release();
      await refresh;
    }
  });

  it('suggests a distinct route when adding the same Claude model with an API key', async () => {
    const element = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => !element['refreshInFlight']);
    const subscription = {
      ...element.modelTable.rows[0],
      credential_type: 'oauth_anthropic_claude_code',
      meta_data: { gateway: { enabled: true } },
    };
    element['models'] = [subscription, secondModel];
    element.openAddModelModal();
    await element.updateComplete;
    const modal =
      element.shadowRoot!.querySelector<AddAIModelModal>('add-ai-model-modal')!;
    await modal.updateComplete;
    expect([...modal.takenGatewayAliases]).to.deep.equal([
      'anthropic/claude-sonnet-4',
    ]);
    modal['_currentModel'] = {
      name: 'Claude API',
      provider_name: 'anthropic',
      model_kind: 'llm',
      api_endpoint: 'https://api.anthropic.com',
      api_key: 'test-key',
    };
    modal['_isOtherModel'] = true;
    await modal.updateComplete;
    const id = modal.shadowRoot!.querySelector<HTMLInputElement>(
      '[data-field="model_identifier"]'
    )!;
    id.value = subscription.model_identifier;
    id.dispatchEvent(new CustomEvent('sl-input'));
    await modal.updateComplete;
    const alias = modal.shadowRoot!.querySelector<HTMLInputElement>(
      '[data-field="model_alias"]'
    )!;
    expect(alias.value).to.equal('anthropic/claude-sonnet-4-api');
    fetchStub
      .withArgs('/api/v1/ai-models', sinon.match({ method: 'POST' }))
      .resolves(
        new Response(JSON.stringify({ id: 'api-route' }), { status: 201 })
      );
    await modal['_handleFormSubmit'](new Event('submit'));
    const post = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'POST')!;
    const payload = JSON.parse(post.args[1].body);
    expect(payload.model_identifier).to.equal(subscription.model_identifier);
    expect(payload.meta_data.gateway.model_alias).to.equal(
      'anthropic/claude-sonnet-4-api'
    );
    expect(payload.meta_data.gateway.enabled).to.be.true;
    expect(payload.api_key).to.equal('test-key');
  });

  it('keeps an open edit and its rows across a same-identity token refresh', async () => {
    const element = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => !element['refreshInFlight']);
    const model = element.modelTable.rows[0];
    element.openEditModal(model);
    expect(element['isModalOpen']).to.be.true;

    const before = fetchStub.callCount;
    localStorage.setItem('accessToken', 'rotated-models-token');
    invalidateApiCaches();
    await waitUntil(
      () => fetchStub.callCount > before && !element['refreshInFlight']
    );
    expect(element['isModalOpen']).to.be.true;
    expect(element['editingModel']?.id).to.equal(model.id);

    accountId = 'different-account';
    invalidateApiCaches();
    await waitUntil(() => !element['refreshInFlight']);
    expect(element['isModalOpen']).to.be.false;
  });

  it('pages the model list at ten by default (#1585)', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(() => !(element as any).isLoading);
    expect(element.modelTable.paginated).to.equal(true);
    expect(element.modelTable.pageSize).to.equal(10);
    expect(element.modelTable.pageSizes).to.deep.equal([10, 25, 50]);
  });

  it('lists the built-in alongside account models and excludes it from mutations', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(() => !(element as any).isLoading);
    const internal = element as unknown as {
      models: AIModel[];
      currentView: string;
      selection: {
        order: string[];
        toggleAll: (selected: boolean) => void;
        selectedItems: AIModel[];
      };
      modelActions: (model: AIModel) => { id: string }[];
    };
    const builtIn = {
      id: 'builtin-model',
      name: 'DeepSeek V4.1 Flash',
      provider_name: 'qwen',
      model_identifier: 'deepseek-v4.1-flash',
      is_built_in: true,
      unpriced: true,
      is_default: true,
      meta_data: {
        gateway: {
          enabled: true,
          model_alias: 'qwen/deepseek-v4.1-flash-hosted',
        },
      },
    } as AIModel;
    internal.models = [...internal.models, builtIn];
    await element.updateComplete;
    expect(element.shadowRoot?.querySelectorAll('.model-row')).to.have.lengthOf(
      2
    );
    expect(element.shadowRoot?.textContent).to.contain('Built-in');
    expect(element.shadowRoot?.querySelector('hosted-allowance')).to.equal(
      null
    );
    expect(
      internal.modelActions(builtIn).map((action) => action.id)
    ).to.deep.equal(['view']);
    expect(internal.selection.order).to.deep.equal(['model-1']);
    internal.selection.toggleAll(true);
    expect(
      internal.selection.selectedItems.map((model) => model.id)
    ).to.deep.equal(['model-1']);
    internal.currentView = 'cards';
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelectorAll('.model-card')
    ).to.have.lengthOf(2);
    const builtInCard = element.shadowRoot?.querySelector(
      '[data-model-id="builtin-model"]'
    );
    const cardText = builtInCard?.textContent || '';
    expect(cardText).to.not.match(/<<<<<<<|=======|>>>>>>>/);
    const badgeLabels = Array.from(
      builtInCard?.querySelectorAll('sl-badge') || []
    ).map((badge) => badge.textContent?.trim());
    expect(
      badgeLabels.filter((label) => label === 'Built-in')
    ).to.have.lengthOf(1);
    expect(
      badgeLabels.filter((label) => label === 'unpriced')
    ).to.have.lengthOf(1);
    expect(badgeLabels.filter((label) => label === 'Default')).to.have.lengthOf(
      1
    );
    expect(builtInCard?.querySelector('list-select-checkbox')).to.equal(null);
  });

  it('links each configured model to its observability detail page', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    const content = (element.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(content).to.contain('Claude Sonnet Primary');
    // Honest stat labels: the window is in the label, not in a subtext that
    // claims a configuration count is a 30-day metric.
    expect(content).to.contain('$ est. · 30d');
    expect(content).to.contain('Requests · 30d');
    expect(content).to.contain('Need attention');
    expect(content).to.contain('$12.34');
    expect(content).to.contain('42 requests');
    expect(content).to.contain('3 active sessions');
    expect(content).to.contain('Attention');
    expect(content).to.contain('preloop/anthropic/claude-sonnet-4');
    expect(content).to.contain('Mini Claw');
    expect(content).to.contain('Priced by account override');
    // One batch request for the page, plus the models list itself: the page
    // must never go back to one call per model.
    const modelScopedCalls = fetchStub
      .getCalls()
      .map((call: sinon.SinonSpyCall) => String(call.args[0]))
      .filter((url: string) => url.startsWith('/api/v1/ai-models/model-1'));
    expect(modelScopedCalls).to.eql([]);

    const nameLink = element.shadowRoot?.querySelector(
      'a.model-link[href="/console/ai-models/model-1"]'
    );
    expect(nameLink).to.not.equal(null);
    expect(connectStub).to.have.been.calledOnce;
    expect(subscribeStub.callCount).to.equal(5);

    const providerSelect = element.shadowRoot?.querySelector(
      'sl-select.provider-filter'
    );
    const statusSelect = element.shadowRoot?.querySelector(
      'sl-select.status-filter'
    );
    expect(providerSelect?.getAttribute('label')).to.equal('Provider');
    expect(statusSelect?.getAttribute('label')).to.equal('Status');
  });

  it('states the token split before the cost in the usage cell', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    const figures = element.shadowRoot!.querySelector(
      'token-figures'
    ) as HTMLElement & { updateComplete: Promise<unknown> };
    expect(figures).to.exist;
    await figures.updateComplete;
    const text = (figures.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('1.2K in');
    expect(text).to.contain('800 out');

    // The cell reads tokens first, then what they cost.
    const cell = figures.closest('.cell-secondary')!;
    const cellText = (cell.textContent || '').replace(/\s+/g, ' ').trim();
    expect(cellText).to.contain('$12.34 est.');
    expect(cellText.indexOf('·')).to.be.lessThan(cellText.indexOf('$12.34'));
  });

  it('keeps the last good list and toolbar when a refresh fails', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;

    await waitUntil(
      () => !element['refreshInFlight'],
      'AI models view did not finish loading'
    );
    await element.updateComplete;
    expect(element.shadowRoot?.querySelector('list-toolbar')).to.exist;

    (element as any).error = 'Failed to refresh models';
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('list-toolbar')).to.exist;
    expect(element.modelTable.rows).to.have.lengthOf(1);
    expect(element.shadowRoot?.querySelector('sl-alert')).to.exist;
  });

  const secondModel = {
    id: 'model-2',
    name: 'GPT-4o Mini',
    provider_name: 'OpenAI',
    model_identifier: 'gpt-4o-mini',
    meta_data: {
      gateway: { enabled: false, model_alias: 'preloop/openai/gpt-4o-mini' },
    },
    is_default: false,
    created_at: '2026-03-01T10:00:00Z',
    updated_at: '2026-03-09T18:30:00Z',
  };

  it('filters models by name and provider', () => {
    const models = [
      {
        id: 'model-1',
        name: 'Claude Sonnet Primary',
        provider_name: 'Anthropic',
        model_identifier: 'claude-sonnet-4',
        created_at: '2026-03-01T10:00:00Z',
        updated_at: '2026-03-09T18:30:00Z',
      },
      secondModel,
    ] as AIModel[];
    expect(
      filterModels(models, 'claude', '', '').map((m) => m.id)
    ).to.deep.equal(['model-1']);
    expect(
      filterModels(models, '', 'OpenAI', '').map((m) => m.id)
    ).to.deep.equal(['model-2']);
    expect(isGatewayEnabled(models[0])).to.equal(false);
    expect(isGatewayEnabled(secondModel as AIModel)).to.equal(false);
    expect(
      filterModels(models, '', '', 'disabled').map((m) => m.id)
    ).to.deep.equal(['model-1', 'model-2']);
    expect(filterModels(models, '', '', 'enabled')).to.deep.equal([]);
  });

  for (const choice of ['unset', 'off']) {
    it(`keeps Classic rows, actions and local search with q and the switch ${choice}`, async () => {
      const original = location.href;
      if (choice === 'off') setNewConsoleForTest(false);
      try {
        history.replaceState(null, '', '/console/ai-models?q=absent#models');
        const element = await fixture<AIModelsView>(
          html`<ai-models-view></ai-models-view>`
        );
        element.onAfterEnter();
        await waitUntil(() => !element['isLoading']);
        await element.updateComplete;
        const root = element.shadowRoot!;
        expect(
          root.querySelector('.model-link')?.getAttribute('href')
        ).to.equal('/console/ai-models/model-1');
        const menu = root.querySelector('.model-row resource-actions');
        await reachMenu(menu);
        expect(
          Array.from(
            menu!.shadowRoot!.querySelectorAll('sl-menu-item'),
            (item) => item.textContent?.trim()
          )
        ).to.deep.equal(['View', 'Edit', 'Remove default', 'Delete']);

        const search = async (value: string): Promise<void> => {
          root
            .querySelector('list-toolbar')!
            .dispatchEvent(
              new CustomEvent('search-change', { detail: { value } })
            );
          await element.updateComplete;
        };
        await search('absent');
        expect(root.textContent).to.include('No models match');
        await search('Primary');
        element.onAfterEnter();
        await element.updateComplete;
        expect(root.querySelectorAll('.model-row')).to.have.length(1);
        expect(element['search']).to.equal('Primary');
        expect(location.search + location.hash).to.equal('?q=absent#models');
      } finally {
        history.replaceState(null, '', original);
        resetConsolePreferencesForTest();
      }
    });
  }

  it('narrows list rows when search matches one model', async () => {
    fetchStub.restore();
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/ai-models?include_executor_eligibility=false') {
        return new Response(
          JSON.stringify([
            {
              id: 'model-1',
              name: 'Claude Sonnet Primary',
              provider_name: 'Anthropic',
              model_identifier: 'claude-sonnet-4',
              meta_data: { gateway: { enabled: true } },
              is_default: true,
              created_at: '2026-03-01T10:00:00Z',
              updated_at: '2026-03-09T18:30:00Z',
            },
            secondModel,
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.startsWith('/api/v1/ai-models/overview')) {
        return new Response(
          JSON.stringify({
            period_start: '2026-02-09T00:00:00Z',
            period_end: '2026-03-09T23:59:59Z',
            models: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response(JSON.stringify({ detail: url }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelectorAll('.model-row')).to.have.lengthOf(
      2
    );

    const toolbar = element.shadowRoot?.querySelector('list-toolbar');
    expect(toolbar).to.exist;
    toolbar!.dispatchEvent(
      new CustomEvent('search-change', {
        detail: { value: 'openai' },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    const rows = element.shadowRoot?.querySelectorAll('.model-row');
    expect(rows).to.have.lengthOf(1);
    expect(rows?.[0].textContent).to.include('GPT-4o Mini');
  });

  it('deletes the selected models from the bulk bar, naming them first', async () => {
    fetchStub.restore();
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/ai-models?include_executor_eligibility=false') {
        return new Response(
          JSON.stringify([
            {
              id: 'model-1',
              name: 'Claude Sonnet Primary',
              provider_name: 'Anthropic',
              model_identifier: 'claude-sonnet-4',
              meta_data: { gateway: { enabled: true } },
              is_default: true,
              created_at: '2026-03-01T10:00:00Z',
              updated_at: '2026-03-09T18:30:00Z',
            },
            secondModel,
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.startsWith('/api/v1/ai-models/overview')) {
        return new Response(
          JSON.stringify({
            period_start: '2026-02-09T00:00:00Z',
            period_end: '2026-03-09T23:59:59Z',
            models: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    const rowCheckbox = element.shadowRoot!.querySelector<HTMLElement>(
      'tr[data-selection-id="model-1"] list-select-checkbox'
    )!;
    expect(rowCheckbox.getAttribute('label')).to.equal(
      'Select Claude Sonnet Primary'
    );
    expect(
      element
        .shadowRoot!.querySelector('table.styled-table')!
        .getAttribute('aria-multiselectable')
    ).to.equal('true');

    element.selection.toggle('model-1');
    element.selection.toggle('model-2');
    await element.updateComplete;

    const bar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(bulkCountText(bar)).to.contain('2 selected');

    const deleteButton = (await bulkActionButton(bar, 'delete'))!;
    deleteButton.click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await (dialog as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialogText = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(dialogText).to.contain('Delete 2 models?');
    expect(dialogText).to.contain('Claude Sonnet Primary, GPT-4o Mini');
    // The default model is called out rather than deleted quietly.
    expect(dialogText).to.contain(
      'Claude Sonnet Primary is the account default'
    );

    const deletes = () =>
      fetchStub
        .getCalls()
        .filter((call) => (call.args[1] as RequestInit)?.method === 'DELETE');
    expect(deletes().length, 'deleted before confirming').to.equal(0);

    const confirmButton = dialog.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="confirm-dialog-confirm"]'
    )!;
    await (confirmButton as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    confirmButton.click();

    await waitUntil(
      () => deletes().length === 2,
      'not every model was deleted'
    );
    expect(
      deletes()
        .map((call) => String(call.args[0]))
        .sort()
    ).to.deep.equal(['/api/v1/ai-models/model-1', '/api/v1/ai-models/model-2']);
    resetConfirmDialogForTests();
  });

  it('names the flows when the server refuses a delete, then forces', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(() => !(element as any).isLoading, 'models did not load', {
      timeout: 5000,
    });
    const deletes: string[] = [];
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).startsWith('/api/v1/ai-models/model-1')
        ),
        sinon.match.has('method', 'DELETE')
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const url = String(input);
        deletes.push(url);
        if (url.endsWith('force=true'))
          return new Response(null, { status: 204 });
        return new Response(
          JSON.stringify({
            detail: {
              code: 'model_in_use',
              message: '3 enabled flows still use this model.',
              flow_count: 3,
              disabled_flow_count: 2,
              flows: [{ id: 'flow-9', name: 'Review flow' }],
            },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } }
        );
      });
    const model = (element as any).models.find(
      (row: AIModel) => row.id === 'model-1'
    );
    (element as any).openDeleteConfirm(model);
    await element.updateComplete;

    await (element as any).deleteModel();
    await element.updateComplete;

    const root = element.shadowRoot!;
    expect((element as any).isDeleteConfirmOpen).to.equal(true);
    expect(
      root.querySelector('[data-testid="delete-model-consumers"]')!.textContent
    ).to.contain('Used by 3 flows');
    expect(
      root.querySelector('[data-testid="delete-model-consumers"]')!.textContent
    ).to.contain('You can see 1 of them');
    expect(
      root.querySelector('[data-testid="delete-model-disabled"]')!.textContent
    ).to.contain('2 disabled flows');
    expect(root.querySelector('sl-dialog a[href="/console/flows/flow-9"]')).to
      .exist;

    await (element as any).deleteModel();

    expect(deletes).to.deep.equal([
      '/api/v1/ai-models/model-1',
      '/api/v1/ai-models/model-1?force=true',
    ]);
    expect((element as any).isDeleteConfirmOpen).to.equal(false);
  });

  it('switches from list rows to cards', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('.model-row')).to.exist;
    expect(element.shadowRoot?.querySelector('.models-grid')).to.equal(null);

    const toolbar = element.shadowRoot?.querySelector('list-toolbar');
    toolbar!.dispatchEvent(
      new CustomEvent('view-change', {
        detail: { value: 'cards' },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('.models-grid')).to.exist;
    expect(element.shadowRoot?.querySelector('.model-card')).to.exist;
    expect(element.shadowRoot?.querySelector('.model-row')).to.equal(null);
    expect(element.shadowRoot?.textContent).to.contain('Default');
    // Cards carry the same one kebab as the rows, not a row of buttons.
    expect(
      element.shadowRoot?.querySelectorAll('.model-card resource-actions')
    ).to.have.lengthOf(1);
  });

  it('pages the cards like the list (#1585)', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    const internal = element as any;
    internal.models = Array.from({ length: 23 }, (_, i) => ({
      id: `model-${i}`,
      name: `Model ${String(i).padStart(2, '0')}`,
      provider_name: 'OpenAI',
      model_identifier: `m-${i}`,
      is_default: false,
      created_at: '2026-03-01T10:00:00Z',
      updated_at: '2026-03-09T18:30:00Z',
    }));
    internal.currentView = 'cards';
    await element.updateComplete;
    const cards = () => element.shadowRoot!.querySelectorAll('.model-card');
    expect(cards()).to.have.lengthOf(internal.modelTable.pageSize);
    expect(element.shadowRoot!.querySelector('table-pagination')).to.exist;
    internal.modelTable.setPageIndex(2);
    await element.updateComplete;
    expect(cards()).to.have.lengthOf(3);
  });

  it('removes the default from the row menu after a review, with Undo', async () => {
    const puts: unknown[] = [];
    let isDefault = true;
    const answer = (body: unknown) =>
      new Response(JSON.stringify(body), {
        headers: { 'Content-Type': 'application/json' },
      });
    fetchStub
      .withArgs(sinon.match(/used-by/))
      .callsFake(async () =>
        answer({ agents: [], flows: [{ id: 'flow', name: 'Nightly triage' }] })
      );
    fetchStub
      .withArgs(sinon.match('default_only=true'))
      .callsFake(async () => answer([]));
    fetchStub
      .withArgs(sinon.match(/ai-models\/model-1(\?|$)/))
      .callsFake(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body));
          puts.push(body);
          isDefault = body.is_default;
        }
        return answer({ id: 'model-1', is_default: isDefault });
      });
    const element = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    await waitUntil(() => !element['isLoading']);
    await element.updateComplete;
    const menu = element.shadowRoot!.querySelector(
      '.model-row resource-actions'
    )!;
    await reachMenu(menu);
    const item = [...menu.shadowRoot!.querySelectorAll('sl-menu-item')].find(
      (n) => n.textContent?.trim() === 'Remove default'
    )!;
    item.click();
    const question = await answerConfirmDialog(true);
    expect(question).to.contain('Nightly triage');
    expect(question).to.contain('Nothing is the default until you choose one.');
    const undo = () =>
      document.querySelector<HTMLElement>('[data-toast-action]');
    await waitUntil(() => !!undo());
    expect(puts).to.deep.equal([
      { is_default: false, expected_default_model_id: 'model-1' },
    ]);
    undo()!.click();
    await waitUntil(() => puts.length === 2);
    expect(puts[1]).to.deep.equal({
      is_default: true,
      expected_default_model_id: null,
    });
    await waitUntil(() =>
      [...document.querySelectorAll('sl-alert')].some((n) =>
        n.textContent!.includes('is the default again')
      )
    );
    await Promise.all(
      [...document.querySelectorAll('sl-alert')].map((toast) => toast.hide())
    );
    await waitUntil(() => !document.querySelector('sl-alert'));
  });

  it('gives each row one kebab holding View, Edit, Set default and Delete', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    const rows = element.shadowRoot?.querySelectorAll('.model-row') ?? [];
    expect(rows).to.have.lengthOf(1);
    const kebabs = element.shadowRoot?.querySelectorAll(
      '.model-row resource-actions[menu-only]'
    );
    expect(kebabs).to.have.lengthOf(1);
    // No solid danger button and no "Set as default" button in the row: the
    // rare action and the destructive one both live in the kebab.
    expect(
      element.shadowRoot?.querySelector(
        '.model-row sl-button[variant="danger"]'
      )
    ).to.equal(null);
    expect(element.shadowRoot?.textContent).to.not.contain('Set as default');

    // The default model is a chip, not a button; the rest of the column is a
    // dash rather than fourteen invitations to change the default.
    const actions = (
      element as unknown as {
        modelActions: (
          model: AIModel
        ) => { id: string; variant?: string; outline?: boolean }[];
      }
    ).modelActions({ id: 'model-1', is_default: false } as AIModel);
    expect(actions.map((action) => action.id)).to.deep.equal([
      'view',
      'edit',
      'set-default',
      'delete',
    ]);
    expect(actions[actions.length - 1].variant).to.equal('danger');

    // What the row actually renders is the menu: in menu-only mode
    // resource-actions sends every action into the dropdown and ignores the
    // outline and separated flags, so the assertion that can fail is the
    // order, with Delete last and its icon in danger red.
    const kebab = kebabs?.[0] as HTMLElement & {
      updateComplete?: Promise<unknown>;
    };
    await reachMenu(kebab);
    const items = kebab.shadowRoot?.querySelectorAll('sl-menu-item') ?? [];
    // The fixture model is already the default, so its menu offers to
    // remove that; Delete is last in either case.
    expect([...items].map((item) => item.textContent?.trim())).to.deep.equal([
      'View',
      'Edit',
      'Remove default',
      'Delete',
    ]);
    const last = items[items.length - 1];
    expect(last.className).to.contain('danger-item');
    expect(last.querySelector('sl-icon')?.getAttribute('style')).to.contain(
      '--sl-color-danger-600'
    );
  });

  it('does not add a prior-window request to every realtime refresh', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;
    await waitUntil(
      () => (element as any).priorFleetSpend !== null,
      'prior window spend never loaded'
    );

    const overviewCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).startsWith('/api/v1/ai-models/overview')
        ).length;
    const overviewUrls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/ai-models/overview'));
    // Mount asks once: the prior window rides on the same request (#1694).
    expect(overviewCalls()).to.equal(1);
    expect(overviewUrls()[0]).to.contain('include_prior_period=true');
    expect((element as any).priorFleetSpend).to.equal(1.25);

    // A websocket refresh is one request and does not ask for the prior
    // window: it moves once a day, and a burst of extra work is what emptied
    // the API connection pool on 2026-09-03.
    await element.fetchModels({ preserveLoadingState: true });
    expect(overviewCalls()).to.equal(2);
    expect(overviewUrls()[1]).not.to.contain('include_prior_period');

    // Even a full reload reuses the loaded prior window while it is current.
    await element.fetchModels();
    await waitUntil(() => overviewCalls() >= 3, 'reload did not fetch');
    expect(overviewCalls()).to.equal(3);
    expect(overviewUrls()[2]).not.to.contain('include_prior_period');
    expect((element as any).priorFleetSpend).to.equal(1.25);
  });

  it('renders compact counts and shared sub-cent spend', async () => {
    const element = (await fixture(
      html`<ai-models-view></ai-models-view>`
    )) as AIModelsView;
    await waitUntil(
      () => !(element as any).isLoading,
      'AI models view did not finish loading'
    );
    await element.updateComplete;

    const format = element as unknown as {
      formatCompactNumber: (value: number) => string;
      formatCurrency: (value: number) => string;
    };
    expect(format.formatCompactNumber(999)).to.equal('999');
    expect(format.formatCompactNumber(18306)).to.equal('18.3K');
    expect(format.formatCompactNumber(572180203)).to.equal('572.2M');
    // A sub-cent estimate is four decimals, never a $0.00 that reads as free.
    expect(formatUsd(0.0042)).to.equal('< $0.01');
    expect(formatUsd(12.3)).to.equal('$12.30');
    expect(formatUsd(0)).to.equal('$0.00');
  });
});

/**
 * The Models page used to count and flag every model with a failure in the
 * window, ignoring the dismissals the Overview and the attention inbox honour.
 * A model marked fixed kept its red badge for as long as the window remembered
 * the failure, which is what taught people to ignore the badge.
 */
describe('AIModelsView attention dismissals', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let dismissalsResponse: any[];
  let dismissalsSupported: boolean;
  let overviewGate: Promise<void> | undefined;
  let dismissalWrites: { url: string; method: string; body: any }[];
  let overviewRequests: string[];
  let fallbackRefused = false;
  let countsDenied = false;
  let lastFailureAt: string;
  let failedRequestsSince: number;
  let countsGate: Promise<void> | null;
  /** #848: what the window says this model served with no price at all. */
  let unpricedRequestCount: number;
  /** Off for the rows that are only unpriced, not failing. */
  let failuresEnabled: boolean;
  let extraAliasFailures: {
    alias: string;
    last_failure_at: string;
    failed_requests: number;
    failed_requests_since: number | null;
  }[];

  const json = (data: unknown) =>
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });

  const overviewRow = (failedSinceAsked: boolean) => ({
    ai_model_id: 'model-1',
    model_name: 'Reviewer model',
    provider_name: 'example-provider',
    model_identifier: 'example-model-1',
    model_alias: 'example/reviewer',
    is_default: false,
    total_requests: 40,
    successful_requests: failuresEnabled ? 31 : 40,
    failed_requests: failuresEnabled ? 9 : 0,
    token_usage: {
      prompt_tokens: 100,
      completion_tokens: 100,
      total_tokens: 200,
    },
    estimated_cost: 1.5,
    unpriced_request_count: unpricedRequestCount,
    active_session_count: 0,
    last_request_at: '2026-09-14T10:00:00Z',
    last_failure_at: failuresEnabled ? lastFailureAt : null,
    last_failure_alias: failuresEnabled ? 'example/reviewer' : null,
    failed_requests_since: failedSinceAsked ? failedRequestsSince : null,
    alias_failures: failuresEnabled
      ? [
          {
            alias: 'example/reviewer',
            last_failure_at: lastFailureAt,
            failed_requests: 9,
            failed_requests_since: failedSinceAsked
              ? failedRequestsSince
              : null,
          },
          ...extraAliasFailures,
        ]
      : [],
    pricing_source: failuresEnabled ? 'catalog' : 'none',
  });

  beforeEach(() => {
    localStorage.removeItem('preloop.models.view_mode');
    localStorage.setItem('accessToken', 'test-access-token');
    dismissalsResponse = [];
    overviewGate = undefined;
    dismissalsSupported = true;
    dismissalWrites = [];
    overviewRequests = [];
    fallbackRefused = false;
    countsDenied = false;
    lastFailureAt = '2026-09-14T09:00:00Z';
    failedRequestsSince = 2;
    countsGate = null;
    unpricedRequestCount = 0;
    failuresEnabled = true;
    extraAliasFailures = [];

    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();

        if (url.startsWith('/api/v1/attention/dismissals')) {
          if (!dismissalsSupported) {
            return new Response('{"detail":"Not Found"}', { status: 404 });
          }
          const method = (init?.method || 'GET').toUpperCase();
          if (method === 'GET') {
            return json({ items: dismissalsResponse });
          }
          if (method === 'DELETE') {
            const itemId = decodeURIComponent(url.split('/').pop()!);
            dismissalWrites.push({ url, method, body: null });
            dismissalsResponse = dismissalsResponse.filter(
              (record) => record.item_id !== itemId
            );
            return new Response(null, { status: 204 });
          }
          const body = JSON.parse(String(init!.body));
          dismissalWrites.push({ url, method, body });
          const record = {
            id: 'dismissal-1',
            item_id: decodeURIComponent(url.split('/').pop()!),
            fingerprint: body.fingerprint,
            reason: body.reason,
            snooze_until: null,
            dismissed_by_user_id: 'user-1',
            dismissed_by_username: 'Jane Doe',
            created_at: '2026-09-14T09:30:00Z',
          };
          // Upsert, as the API does: a failure marker and an unpriced marker
          // for the same model are two rows, not one.
          dismissalsResponse = [
            ...dismissalsResponse.filter(
              (existing) => existing.item_id !== record.item_id
            ),
            record,
          ];
          return json(record);
        }

        if (url === '/api/v1/ai-models?include_executor_eligibility=false') {
          return json([
            {
              id: 'model-1',
              name: 'Reviewer model',
              provider_name: 'example-provider',
              model_identifier: 'example-model-1',
              meta_data: {
                gateway: { enabled: true, model_alias: 'example/reviewer' },
              },
              is_default: false,
              created_at: '2026-09-01T10:00:00Z',
              updated_at: '2026-09-14T10:00:00Z',
            },
          ]);
        }

        if (url.endsWith('/auth/users/me')) return json({ permissions: null });
        if (url.startsWith('/api/v1/ai-models/overview/failure-counts')) {
          overviewRequests.push(url);
          if (fallbackRefused) return new Response(null, { status: 404 });
          if (countsGate) await countsGate;
          if (countsDenied) return new Response(null, { status: 403 });
          return json({ 'model-1': failedRequestsSince });
        }

        if (url.startsWith('/api/v1/ai-models/overview')) {
          overviewRequests.push(url);
          if (overviewGate) await overviewGate;
          return json({
            period_start: '2026-08-15T00:00:00Z',
            period_end: '2026-09-14T23:59:59Z',
            prior_period_estimated_cost: 3,
            cost_withheld: fallbackRefused && url.includes('failed_since'),
            models: [overviewRow(url.includes('failed_since'))],
          });
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${url}` }),
          { status: 500, headers: { 'Content-Type': 'application/json' } }
        );
      });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
  });

  const mount = async (
    onCatalogue?: (view: AIModelsView) => void
  ): Promise<AIModelsView> => {
    const element = await fixture<AIModelsView>(
      html`<ai-models-view></ai-models-view>`
    );
    if (onCatalogue) {
      await waitUntil(() => element.modelTable.rows.length > 0);
      onCatalogue(element);
    }
    await waitUntil(
      () => !element['isLoading'] && !element['refreshInFlight'],
      'Model catalogue, usage and dismissals did not finish loading'
    );
    await element.updateComplete;
    return element;
  };

  const healthBadge = (element: AIModelsView) =>
    element.shadowRoot!.querySelector(
      'tr[data-selection-id="model-1"] sl-badge.status-chip'
    ) as HTMLElement;

  it('flags a failing model nobody has acknowledged', async () => {
    const element = await mount();

    expect((element as any).modelsNeedingAttentionCount).to.equal(1);
    expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
    // Nothing is acknowledged, so there is no "since" count to ask for.
    expect(overviewRequests.some((url) => url.includes('failed_since'))).to.be
      .false;
  });

  it('does not flag a model whose failures were marked fixed', async () => {
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: `last:${lastFailureAt}`,
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-14T09:30:00Z',
      },
    ];

    let release!: () => void;
    overviewGate = new Promise((resolve) => (release = resolve));
    const element = await mount((view) => {
      // The catalogue can finish before the usage facts needed by the badge.
      expect(view.modelTable.rows).to.have.length(1);
      expect(healthBadge(view)).to.be.null;
      release();
    });

    expect((element as any).modelsNeedingAttentionCount).to.equal(0);
    const badge = healthBadge(element);
    // 9 of 40 requests failed in the window: acknowledged, not healthy.
    expect(badge.textContent!.trim()).to.equal('Acknowledged');
    expect(badge.getAttribute('variant')).to.equal('neutral');
    // The claim stays checkable: the badge says when it was made.
    expect(badge.getAttribute('title')).to.contain('Marked fixed');
    // An acknowledged model offers no second dismissal.
    expect(
      element.shadowRoot!.querySelector('[data-testid="dismiss-model-1"]')
    ).to.equal(null);
  });

  const fixedMarker = () => ({
    id: 'dismissal-1',
    item_id: 'model:example/reviewer',
    fingerprint: `last:${lastFailureAt}`,
    reason: 'fixed',
    snooze_until: null,
    dismissed_by_user_id: 'user-1',
    dismissed_by_username: 'Jane Doe',
    created_at: '2026-09-14T09:30:00Z',
  });

  const withCounts = async (
    element: AIModelsView,
    total: number,
    failed: number
  ) => {
    const overview = new Map((element as any).modelOverview);
    overview.set('model-1', {
      ...(overview.get('model-1') as any),
      total_requests: total,
      successful_requests: total - failed,
      failed_requests: failed,
    });
    (element as any).modelOverview = overview;
    await element.updateComplete;
  };

  it('never calls an acknowledged model with a high failure rate Healthy (B-13)', async () => {
    dismissalsResponse = [fixedMarker()];
    const element = await mount();
    await withCounts(element, 73, 50);
    const badge = healthBadge(element);
    expect(badge.textContent!.trim()).to.equal('Acknowledged');
    expect(badge.getAttribute('title')).to.contain('50 of 73 requests failed');
    expect(badge.getAttribute('title')).to.contain('Marked fixed');
  });

  it('keeps Healthy for an acknowledged model with a low failure rate', async () => {
    dismissalsResponse = [fixedMarker()];
    const element = await mount();
    await withCounts(element, 1000, 10);
    expect(healthBadge(element).textContent!.trim()).to.equal('Healthy');
  });

  it('pluralises the active session chip (B-12)', async () => {
    const element = await mount();
    const overview = new Map((element as any).modelOverview);
    overview.set('model-1', {
      ...(overview.get('model-1') as any),
      active_session_count: 1,
    });
    (element as any).modelOverview = overview;
    await element.updateComplete;
    const text = (element.shadowRoot!.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('1 active session');
    expect(text).to.not.contain('1 active sessions');
  });

  it('splits the Need attention count into unpriced and failing (B-03)', async () => {
    unpricedRequestCount = 4;
    const element = await mount();
    const card = Array.from(
      element.shadowRoot!.querySelectorAll('.summary-card')
    ).find((node) => node.textContent?.includes('Need attention'))!;
    const text = (card.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('1 unpriced · 1 failing');
    expect(text).to.not.contain('unpriced or failing');
  });

  it('still counts an acknowledged model that has unpriced requests', async () => {
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: `last:${lastFailureAt}`,
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-14T09:30:00Z',
      },
    ];
    const element = await mount();
    const overview = new Map((element as any).modelOverview);
    overview.set('model-1', {
      ...(overview.get('model-1') as any),
      unpriced_request_count: 4,
    });
    (element as any).modelOverview = overview;
    await element.updateComplete;

    // Dismissing a failure says nothing about a missing price.
    expect((element as any).modelsNeedingAttentionCount).to.equal(1);
  });

  it('keeps new failure counts but honors a refusal on the fallback overview', async () => {
    fallbackRefused = true;
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: 'last:2026-09-13T08:00:00Z',
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-13T08:30:00Z',
      },
    ];
    const element = await mount();
    await waitUntil(() => !element['refreshInFlight']);
    expect(sinceText(element)).to.equal('2 failed since fix');
    expect(element['fleetSpend']).to.equal(null);
    expect(element['priorFleetSpend']).to.equal(null);
  });

  it('flags the model again after a newer failure and counts only the new ones', async () => {
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        // Acknowledged an older failure than the one the window now reports.
        fingerprint: 'last:2026-09-13T08:00:00Z',
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-13T08:30:00Z',
      },
    ];

    const element = await mount();
    await waitUntil(
      () =>
        Boolean(
          element.shadowRoot!.querySelector(
            '[data-testid="since-marker-model-1"]'
          )
        ),
      'the failures-since line never rendered'
    );

    expect((element as any).modelsNeedingAttentionCount).to.equal(1);
    expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
    const since = element.shadowRoot!.querySelector(
      '[data-testid="since-marker-model-1"]'
    )!;
    // The news is what arrived after the fix, not the window's whole tally.
    expect(since.textContent!.replace(/\s+/g, ' ')).to.contain(
      '2 failed since fix'
    );
    const splitRequest = overviewRequests.find((url) =>
      url.includes('failed_since')
    )!;
    expect(splitRequest).to.match(
      /^\/api\/v1\/ai-models\/overview\/failure-counts\?/
    );
    expect(decodeURIComponent(splitRequest)).to.contain(
      'failed_since=model-1:2026-09-13T08:00:00Z'
    );
  });

  const sinceText = (element: AIModelsView) =>
    element
      .shadowRoot!.querySelector('[data-testid="since-marker-model-1"]')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim();

  const refreshWithPendingCounts = async (
    element: AIModelsView,
    whilePending: () => void
  ) => {
    let release!: () => void;
    countsGate = new Promise((resolve) => (release = resolve));
    const countRequests = () =>
      overviewRequests.filter((url) => url.includes('failure-counts')).length;
    const before = countRequests();
    const refresh = element.fetchModels({ preserveLoadingState: true });
    try {
      await waitUntil(() => countRequests() > before);
      await element.updateComplete;
      whilePending();
    } finally {
      release();
      await refresh;
      await element.updateComplete;
    }
  };

  it('drops the confirmed count and both spend periods on a denied refresh', async () => {
    dismissalsResponse = [fixedMarker()];
    lastFailureAt = '2026-09-14T10:00:00Z';
    const element = await mount();
    await waitUntil(() => !element['refreshInFlight']);
    expect(element['fleetSpend']).to.equal(1.5);
    expect(element['priorFleetSpend']).to.equal(3);

    countsDenied = true;
    await refreshWithPendingCounts(element, () => {
      expect(sinceText(element)).to.equal('2 failed since fix');
    });
    expect(sinceText(element)).to.be.undefined;
    expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
    expect(element['fleetSpend']).to.equal(null);
    expect(element['priorFleetSpend']).to.equal(null);
  });

  it('keeps the Fleet health row steady until the new count arrives for the same marker', async () => {
    dismissalsResponse = [{ ...fixedMarker(), reason: 'expected' }];
    lastFailureAt = '2026-09-14T10:00:00Z';
    const element = await mount();
    await waitUntil(() => !element['refreshInFlight']);
    const height = () =>
      healthBadge(element).closest('tr')!.getBoundingClientRect().height;
    expect(sinceText(element)).to.equal('2 failed since marked expected');
    const before = height();

    failedRequestsSince = 3;
    lastFailureAt = '2026-09-14T11:00:00Z';
    await refreshWithPendingCounts(element, () => {
      expect(height()).to.equal(before);
      expect(sinceText(element)).to.equal('2 failed since marked expected');
    });
    expect(sinceText(element)).to.equal('3 failed since marked expected');
    expect(height()).to.equal(before);

    dismissalsResponse = [fixedMarker()];
    await element.fetchModels({ preserveLoadingState: true });
    await element.updateComplete;
    expect(sinceText(element)).to.be.undefined;
  });

  it('never shows the previous count for a different acknowledgement or alias', async () => {
    dismissalsResponse = [fixedMarker()];
    lastFailureAt = '2026-09-14T10:00:00Z';
    const element = await mount();
    await waitUntil(() => !element['refreshInFlight']);
    expect(sinceText(element)).to.equal('2 failed since fix');

    dismissalsResponse = [fixedMarker()];
    lastFailureAt = '2026-09-14T11:00:00Z';
    failedRequestsSince = 1;
    await refreshWithPendingCounts(element, () => {
      expect(sinceText(element)).to.be.undefined;
    });
    expect(sinceText(element)).to.equal('1 failed since fix');

    extraAliasFailures = [
      {
        alias: 'example/other',
        last_failure_at: '2026-09-14T12:00:00Z',
        failed_requests: 4,
        failed_requests_since: null,
      },
    ];
    dismissalsResponse = [
      { ...dismissalsResponse[0], item_id: 'model:example/other' },
    ];
    failedRequestsSince = 4;
    await refreshWithPendingCounts(element, () => {
      expect(sinceText(element)).to.be.undefined;
    });
    expect(sinceText(element)).to.equal('4 failed since fix');
  });

  it('keeps a two-alias row flagged after only the newest alias is dismissed', async () => {
    extraAliasFailures = [
      {
        alias: 'example/reviewer-old',
        last_failure_at: '2026-09-13T08:00:00Z',
        failed_requests: 4,
        failed_requests_since: null,
      },
    ];
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: `last:${lastFailureAt}`,
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-14T09:30:00Z',
      },
    ];

    const element = await mount();

    expect((element as any).modelsNeedingAttentionCount).to.equal(1);
    expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
  });

  it('dismisses a row with the item id and fingerprint the inbox uses', async () => {
    const element = await mount();

    const menu = element.shadowRoot!.querySelector(
      'tr[data-selection-id="model-1"] .dismiss-dropdown sl-menu'
    )!;
    menu.dispatchEvent(
      new CustomEvent('sl-select', { detail: { item: { value: 'snoozed' } } })
    );
    await waitUntil(
      () => dismissalWrites.length > 0,
      'the dismissal was never written'
    );

    expect(dismissalWrites[0].method).to.equal('PUT');
    // The id and fingerprint the inbox derives for the same failures, so a
    // dismissal made here is honoured there.
    expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
      'model:example/reviewer'
    );
    expect(dismissalWrites[0].body).to.deep.equal({
      fingerprint: `last:${lastFailureAt}`,
      reason: 'snoozed',
      snooze_days: 7,
    });

    await waitUntil(
      () => healthBadge(element).textContent!.trim() === 'Acknowledged',
      'the row stayed flagged after being snoozed'
    );
  });

  it('offers no dismiss control against a server without the endpoint', async () => {
    dismissalsSupported = false;

    const element = await mount();

    expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
    expect(
      element.shadowRoot!.querySelector('[data-testid="dismiss-model-1"]')
    ).to.equal(null);
  });

  /**
   * #848. A model can be unpriced on purpose: a local model, a flat-rate
   * subscription, a bill settled outside Preloop. Until now the only way to
   * quiet one was to price it at $0, which records a false cost.
   */
  describe('unpriced requests marked expected', () => {
    const unpricedMarker = (overrides: Record<string, unknown> = {}) => ({
      id: 'dismissal-unpriced',
      item_id: 'model-unpriced:example/reviewer',
      fingerprint: 'unpriced:example/reviewer',
      reason: 'expected',
      snooze_until: null,
      dismissed_by_user_id: 'user-1',
      dismissed_by_username: 'Jane Doe',
      created_at: '2026-09-14T09:30:00Z',
      ...overrides,
    });

    const failureMarker = () => ({
      id: 'dismissal-1',
      item_id: 'model:example/reviewer',
      fingerprint: `last:${lastFailureAt}`,
      reason: 'fixed',
      snooze_until: null,
      dismissed_by_user_id: 'user-1',
      dismissed_by_username: 'Jane Doe',
      created_at: '2026-09-14T09:30:00Z',
    });

    const selectMenuItem = async (element: AIModelsView, value: string) => {
      const menu = element.shadowRoot!.querySelector(
        'tr[data-selection-id="model-1"] .dismiss-dropdown sl-menu'
      )!;
      menu.dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value } } })
      );
      await waitUntil(
        () => dismissalWrites.length > 0,
        'the dismissal was never written'
      );
      await element.updateComplete;
    };

    beforeEach(() => {
      failuresEnabled = false;
      unpricedRequestCount = 12;
    });

    it('counts and badges a model nobody has marked', async () => {
      const element = await mount();

      expect((element as any).modelsNeedingAttentionCount).to.equal(1);
      expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
      // The row says what ends it, not only that something is wrong.
      const line = element.shadowRoot!.querySelector(
        '[data-testid="unpriced-model-1"]'
      )!;
      expect(line.textContent!.replace(/\s+/g, ' ')).to.contain(
        '12 requests unpriced'
      );
      expect(line.getAttribute('title')).to.contain('Apply to past usage');
    });

    it('writes the item id and fingerprint the inbox reads', async () => {
      const element = await mount();

      await selectMenuItem(element, 'unpriced-expected');

      expect(dismissalWrites[0].method).to.equal('PUT');
      expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
        'model-unpriced:example/reviewer'
      );
      expect(dismissalWrites[0].body).to.deep.equal({
        fingerprint: 'unpriced:example/reviewer',
        reason: 'expected',
      });
    });

    it('snoozes the price question for seven days', async () => {
      const element = await mount();

      await selectMenuItem(element, 'unpriced-snoozed');

      expect(dismissalWrites[0].body).to.deep.equal({
        fingerprint: 'unpriced:example/reviewer',
        reason: 'snoozed',
        snooze_days: 7,
      });
    });

    it('drops the model out of the count and badges it Healthy', async () => {
      dismissalsResponse = [unpricedMarker()];

      const element = await mount();

      expect((element as any).modelsNeedingAttentionCount).to.equal(0);
      const badge = healthBadge(element);
      expect(badge.textContent!.trim()).to.equal('Healthy');
      // The claim stays checkable: the badge says when it was made.
      expect(badge.getAttribute('title')).to.contain('marked expected');
      // Nothing left to acknowledge, so no menu.
      expect(
        element.shadowRoot!.querySelector('[data-testid="dismiss-model-1"]')
      ).to.equal(null);
    });

    // The opposite of a failure marker: the fingerprint has no timestamp in
    // it, so more unpriced traffic is not news.
    it('stays quiet when newer unpriced requests arrive', async () => {
      dismissalsResponse = [unpricedMarker()];
      unpricedRequestCount = 9000;

      const element = await mount();

      expect((element as any).modelsNeedingAttentionCount).to.equal(0);
      expect(healthBadge(element).textContent!.trim()).to.equal('Healthy');
    });

    it('flags the model again once the snooze has run out', async () => {
      dismissalsResponse = [
        unpricedMarker({
          reason: 'snoozed',
          snooze_until: '2020-01-01T00:00:00Z',
        }),
      ];

      const element = await mount();

      expect((element as any).modelsNeedingAttentionCount).to.equal(1);
      expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
    });

    it('restores a marked model from its row', async () => {
      dismissalsResponse = [unpricedMarker()];

      const element = await mount();
      const restore = element.shadowRoot!.querySelector(
        '[data-testid="restore-unpriced-model-1"]'
      ) as HTMLElement;
      expect(restore).to.exist;
      restore.click();
      await waitUntil(
        () => dismissalWrites.length > 0,
        'the restore was never written'
      );

      expect(dismissalWrites[0].method).to.equal('DELETE');
      expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
        'model-unpriced:example/reviewer'
      );
      await waitUntil(
        () => healthBadge(element).textContent!.trim() === 'Attention',
        'the row stayed healthy after being restored'
      );
      expect((element as any).modelsNeedingAttentionCount).to.equal(1);
    });

    // Two independent facts, two independent markers.
    it('keeps a failing and unpriced row flagged until both are marked', async () => {
      failuresEnabled = true;
      dismissalsResponse = [failureMarker()];

      const element = await mount();

      expect((element as any).modelsNeedingAttentionCount).to.equal(1);
      expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
      // The menu offers only the claim that is still open.
      const values = [
        ...element.shadowRoot!.querySelectorAll(
          'tr[data-selection-id="model-1"] .dismiss-dropdown sl-menu sl-menu-item'
        ),
      ].map((item) => item.getAttribute('value'));
      expect(values).to.eql(['unpriced-expected', 'unpriced-snoozed']);

      await selectMenuItem(element, 'unpriced-expected');
      await waitUntil(
        () => healthBadge(element).textContent!.trim() === 'Acknowledged',
        'the row stayed flagged after both markers were taken'
      );
      expect((element as any).modelsNeedingAttentionCount).to.equal(0);
      expect(healthBadge(element).getAttribute('title')).to.contain(
        'Marked fixed'
      );
      expect(healthBadge(element).getAttribute('title')).to.contain(
        'marked expected'
      );
    });

    it('offers both sets of answers on a row that is failing and unpriced', async () => {
      failuresEnabled = true;

      const element = await mount();

      const values = [
        ...element.shadowRoot!.querySelectorAll(
          'tr[data-selection-id="model-1"] .dismiss-dropdown sl-menu sl-menu-item'
        ),
      ].map((item) => item.getAttribute('value'));
      expect(values).to.eql([
        'expected',
        'snoozed',
        'fixed',
        'unpriced-expected',
        'unpriced-snoozed',
      ]);
    });

    it('offers no unpriced control against a server without the endpoint', async () => {
      dismissalsSupported = false;

      const element = await mount();

      expect(healthBadge(element).textContent!.trim()).to.equal('Attention');
      expect(
        element.shadowRoot!.querySelector('[data-testid="dismiss-model-1"]')
      ).to.equal(null);
    });
  });
});
