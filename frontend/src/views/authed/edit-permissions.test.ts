import { fixture, fixtureSync, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { LitElement } from 'lit';
import { ApiError, getUserProfile, invalidateApiCaches } from '../../api';
import type { CostAnalyticsSummaryResponse } from '../../types';
import {
  mockApi,
  type MockApi,
  signInForTest,
  TEST_PROFILE,
} from '../../test-helpers/capability-api';
import '../../components/budget-policy-editor';
import '../../components/team-budgets-panel';
import './settings/ai-models-view';
import './settings/ai-model-detail-view';
import './settings/user-management-view';
import './settings/team-management-view';
import './settings/invitation-management-view';
import './cost-view';

const model = {
  id: 'model-example',
  name: 'Example model',
  provider_name: 'openai',
  model_identifier: 'example',
  model_kind: 'llm',
  is_default: false,
};
// A truthful price read for the model above. The detail view only offers a
// price editor when the read is bound to the same model.
const pricing = {
  ai_model_id: model.id,
  source: 'none',
  price: {},
  currency: 'USD',
  fetch_supported: false,
};

function costSummary(): CostAnalyticsSummaryResponse {
  return {
    period_start: '2026-01-01T00:00:00Z',
    period_end: '2026-02-01T00:00:00Z',
    total_requests: 0,
    successful_requests: 0,
    failed_requests: 0,
    estimated_cost: 0,
    token_usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
    budget: {
      monthly_limit_usd: null,
      soft_limit_usd: null,
      current_spend_usd: 0,
      soft_limit_exceeded: false,
      hard_limit_exceeded: false,
    },
    requests_by_day: [],
    usage_by_model: [],
    usage_by_flow: [],
    usage_by_session: [],
  };
}

function mockPermissions(permissions: string[] | null | 'unknown'): MockApi {
  signInForTest();
  invalidateApiCaches();
  return mockApi({
    routes: [
      {
        path: '/api/v1/auth/users/me',
        status: permissions === 'unknown' ? 503 : 200,
        body: permissions === 'unknown' ? {} : { ...TEST_PROFILE, permissions },
      },
      {
        path: '/api/v1/features',
        body: {
          features: {
            user_management: true,
            billing: true,
            model_price_overrides: true,
            rbac: true,
          },
        },
      },
      {
        path: '/api/v1/invitations',
        body: { invitations: [], total: 0, skip: 0, limit: 100 },
      },
      { path: '/api/v1/users/user-example/roles', body: [] },
      { path: '/api/v1/budget/policies', body: [] },
      {
        path: '/api/v1/configuration-capabilities',
        body: { advanced_budget_administration: false },
      },
    ],
  });
}

const surfaces = [
  ['budget-policy-editor', 'Add limit'],
  ['team-budgets-panel', 'Add team budget'],
  ['ai-models-view', 'Add model'],
  ['ai-model-detail-view', 'model actions'],
  ['user-management-view', 'Invite people'],
  ['team-management-view', 'Create team'],
  ['invitation-management-view', 'Invite people'],
  ['cost-view', 'Configure limits'],
] as const;

describe('Edit controls permission states', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });
  for (const [tag, label] of surfaces) {
    for (const state of [
      'rbac off',
      'readonly',
      'unknown',
      ...(tag === 'budget-policy-editor' || tag === 'team-budgets-panel'
        ? ['explicit readonly']
        : []),
    ] as const) {
      it(`${tag}: ${state} gates ${label}`, async () => {
        const api = mockPermissions(
          state === 'unknown' ? 'unknown' : state === 'readonly' ? [] : null
        );
        const prototype = customElements.get(tag)!.prototype;
        for (const method of [
          'load',
          'loadCopilotConnection',
          'loadData',
          'loadPolicies',
          'loadSubjects',
          'fetchModels',
          'fetchUsers',
          'fetchTeams',
          'fetchRoles',
          'refresh',
        ]) {
          if (typeof prototype[method] === 'function')
            sinon.stub(prototype, method).resolves();
        }
        // Join the controller's request synchronously. A failed profile read
        // is not cached, so waiting for first paint could start a second one.
        const element = fixtureSync<LitElement>(document.createElement(tag));
        const view = element as any;
        await getUserProfile().catch((error: unknown) => {
          if (state !== 'unknown' || !(error instanceof ApiError)) throw error;
          expect(error.status).to.equal(503);
        });
        if (tag === 'user-management-view' || tag === 'team-management-view') {
          // The feature response enables the separate assign_roles check.
          await waitUntil(() => view.advancedRolesEnabled);
        }
        if (tag === 'invitation-management-view') {
          await waitUntil(() => !view.isLoading);
        }
        await element.updateComplete;
        expect(api.callsTo('/api/v1/auth/users/me').length).to.equal(1);
        expect(view.editPermissions.loaded).to.equal(state !== 'unknown');
        Object.assign(view, {
          readOnly: state === 'explicit readonly',
          loading: false,
          isLoading: false,
          featureEnabled: true,
          loadingFeatures: false,
          loadingPolicies: false,
          error: null,
          models: [model],
          model,
          modelId: model.id,
          pricing,
          policies: [
            {
              id: 'policy-example',
              subject_type: 'global',
              period: 'monthly',
              hard_limit_usd: 10,
              current_spend_usd: 0,
            },
          ],
          roles: [],
          teamMembers: [],
          availableRoles: [],
          usage: [
            { team_id: 'team-example', team_name: 'Example team', cost_usd: 0 },
          ],
          budgets: [
            {
              id: 'budget-example',
              team_id: 'team-example',
              team_name: 'Example team',
              period: 'monthly',
              hard_limit_usd: 10,
            },
          ],
          teams: [{ id: 'team-example', name: 'Example team', roles: [] }],
          users: [
            {
              id: 'user-example',
              username: 'example',
              email: 'user@example.com',
              is_active: true,
              roles: [],
            },
          ],
          invitations: [],
          summary: costSummary(),
          priceOverridesEnabled: true,
        });
        view.requestUpdate();
        await element.updateComplete;
        if (tag === 'ai-model-detail-view') {
          const actions = element.shadowRoot!.querySelector(
            'resource-actions'
          ) as any;
          expect(actions?.actions?.length ?? 0).to.equal(
            state === 'rbac off' ? 2 : 0
          );
          expect(view.canEditPrice).to.equal(state === 'rbac off');
        } else if (tag === 'cost-view') {
          const container = document.createElement('div');
          const { render } = await import('lit');
          render(view.renderBudgets(), container);
          const card = container.querySelector('budget-health-card') as any;
          expect(card?.configurable).to.equal(state === 'rbac off');
        } else {
          const button = [
            ...element.shadowRoot!.querySelectorAll('sl-button'),
          ].find((item) => item.textContent?.includes(label)) as any;
          expect(!!button && !button.disabled).to.equal(state === 'rbac off');
        }
        const mutationLabels =
          tag === 'user-management-view'
            ? [
                'Manage roles',
                'Edit account membership',
                'Deactivate account membership',
              ]
            : tag === 'team-management-view'
              ? ['Manage roles', 'Edit team', 'Delete team']
              : [];
        for (const title of mutationLabels) {
          // Row actions live in the row's kebab menu (DESIGN.md tables).
          const button = [
            ...element.shadowRoot!.querySelectorAll('.row-menu sl-menu-item'),
          ].find((item) => item.textContent?.trim() === title) as any;
          expect(button, title).to.exist;
          expect(button.disabled, title).to.equal(state !== 'rbac off');
        }
        if (tag === 'budget-policy-editor') {
          expect(!!element.shadowRoot!.querySelector('sl-dropdown')).to.equal(
            state === 'rbac off'
          );
        }
        if (tag === 'team-budgets-panel') {
          const remove = [
            ...element.shadowRoot!.querySelectorAll('sl-button'),
          ].find((item) => item.textContent?.includes('Remove'));
          expect(!!remove).to.equal(state === 'rbac off');
        }
        if (tag === 'ai-models-view') {
          expect(
            view.modelActions(model).map((action: any) => action.id)
          ).to.deep.equal(
            state === 'rbac off'
              ? ['view', 'edit', 'set-default', 'delete']
              : ['view']
          );
        }
      });
    }
  }
});

describe('Model mutation permission split', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });
  for (const [permission, actionIds] of [
    ['create_ai_models', ['view']],
    ['edit_ai_models', ['view', 'edit', 'set-default']],
    ['delete_ai_models', ['view', 'delete']],
  ] as const) {
    it(`grants only ${permission}`, async () => {
      signInForTest();
      invalidateApiCaches();
      mockApi({ profile: { ...TEST_PROFILE, permissions: [permission] } });
      const prototype = customElements.get('ai-models-view')!.prototype;
      sinon.stub(prototype, 'fetchModels').resolves();
      const element = await fixture<LitElement>(
        document.createElement('ai-models-view')
      );
      const view = element as any;
      await waitUntil(() => view.editPermissions.loaded);
      Object.assign(view, {
        models: [model],
        isLoading: false,
        loading: false,
        error: null,
      });
      view.requestUpdate();
      await element.updateComplete;
      expect(
        view.modelActions(model).map((action: any) => action.id)
      ).to.deep.equal(actionIds);
      const add = [...element.shadowRoot!.querySelectorAll('sl-button')].find(
        (button) => button.textContent?.includes('Add model')
      ) as any;
      expect(add.disabled).to.equal(permission !== 'create_ai_models');
      expect(view.renderBulkBar() !== null).to.equal(
        permission === 'delete_ai_models'
      );
    });
  }
});

describe('Endpoint permission regression guards', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });
  for (const permissions of [
    [],
    ['manage_budgets'],
    ['edit_ai_models'],
    ['assign_roles'],
  ]) {
    it(`uses endpoint permissions for ${JSON.stringify(permissions)}`, async () => {
      const api = mockPermissions(permissions);
      const mutations = (): string[] =>
        api.calls
          .filter((call) => call.method !== 'GET')
          .map((call) => call.path);
      for (const [tag, methods] of [
        ['ai-model-detail-view', ['loadData']],
        ['cost-view', ['load', 'loadCopilotConnection']],
        ['user-management-view', ['fetchUsers', 'fetchRoles']],
      ] as const) {
        const proto = customElements.get(tag)!.prototype;
        for (const method of methods)
          if (typeof proto[method] === 'function')
            sinon.stub(proto, method).resolves();
      }
      const detail = await fixture<LitElement>(
        '<ai-model-detail-view></ai-model-detail-view>'
      );
      const cost = await fixture<LitElement>('<cost-view></cost-view>');
      const users = await fixture<LitElement>(
        '<user-management-view></user-management-view>'
      );
      await waitUntil(
        () =>
          (detail as any).editPermissions.loaded &&
          (cost as any).editPermissions.loaded &&
          (users as any).editPermissions.loaded &&
          (users as any).advancedRolesEnabled
      );
      const d = detail as any,
        c = cost as any,
        u = users as any;
      d.priceOverridesEnabled = true;
      d.modelId = model.id;
      d.model = model;
      d.pricing = pricing;
      expect(d.canEditPrice).to.equal(permissions.includes('edit_ai_models'));
      c.loading = false;
      c.summary = {
        ...costSummary(),
        price_catalog: {
          fetched_at: '2020-01-01T00:00:00Z',
          model_count: 1,
        },
      };
      await Promise.all([
        detail.updateComplete,
        cost.updateComplete,
        users.updateComplete,
      ]);
      const catalog = cost.shadowRoot!;
      expect(
        catalog.querySelector('.metric-grid token-figures')
      ).to.have.nested.property('usage.total_tokens', 0);
      expect(api.callsTo('/api/v1/cost/summary').length).to.equal(0);
      expect(!!catalog.querySelector('.catalog-action')).to.equal(
        permissions.includes('edit_ai_models')
      );
      c.openPriceOverrideEditor(null);
      await cost.updateComplete;
      expect(c.priceDialogOpen).to.equal(
        permissions.includes('edit_ai_models')
      );
      if (!permissions.includes('edit_ai_models')) {
        await d.fetchProviderPrice();
        await d.savePrice();
        await c.savePriceOverride();
        await c.removeOverride();
        expect(mutations()).to.deep.equal([]);
      }
      await u.openRoleModal({ id: 'user-example', roles: [] });
      await users.updateComplete;
      expect(u.isRoleModalOpen).to.equal(permissions.includes('assign_roles'));
      if (!permissions.includes('assign_roles')) {
        await u.handleToggleRole('role-example', true);
        expect(mutations()).to.deep.equal([]);
      }
    });
  }
});
