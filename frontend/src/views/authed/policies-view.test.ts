import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import shoelaceLight from '@shoelace-style/shoelace/dist/themes/light.css?inline';
import shoelaceDark from '@shoelace-style/shoelace/dist/themes/dark.css?inline';

import { answerConfirmDialog } from '../../utils/test-confirm-dialog';

import { invalidateApiCaches } from '../../api';
import '../../components/view-header.ts';
import './policies-view';
import { Router, type RouterLocation } from '../../router';
import './tool-rule-page';
import type { ToolRulePage } from './tool-rule-page';
import { conditionTypeFor } from './policies-view';
import type { PoliciesView } from './policies-view';

describe('conditionTypeFor', () => {
  it('classifies simple comparisons as simple', () => {
    expect(conditionTypeFor('moderation.flagged == true')).to.equal('simple');
    expect(conditionTypeFor('injection.score > 0.7')).to.equal('simple');
    expect(conditionTypeFor('pii.found != true')).to.equal('simple');
  });

  it('classifies CEL operators and functions as cel', () => {
    expect(conditionTypeFor('!args.enabled')).to.equal('cel');
    expect(conditionTypeFor("args.priority in ['critical','high']")).to.equal(
      'cel'
    );
    expect(conditionTypeFor('args.ok ? true : false')).to.equal('cel');
    expect(conditionTypeFor('args.name.contains("x")')).to.equal('cel');
    expect(conditionTypeFor('a && b')).to.equal('cel');
  });
});

describe('PoliciesView', () => {
  let fetchStub: sinon.SinonStub;

  function json(data: unknown, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function createFetchStub(
    opts: {
      tools?: unknown[];
      workflows?: unknown[];
      modelIORules?: unknown[];
      toolsFail?: boolean;
      approval?: Record<string, unknown>;
      registry?: Array<Record<string, unknown>>;
      registryFailure?: boolean;
      emptyVersions?: boolean;
      features?: Record<string, boolean>;
      exportStatus?: () => number;
    } = {}
  ) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (url.endsWith('/auth/users/me')) return json({ permissions: null });
        if (url.endsWith('/api/v1/tools')) return json(opts.tools ?? []);
        if (url.includes('/tools/recent-calls')) return json([]);
        if (url.endsWith('/tool-configurations') && method === 'POST')
          return json({ id: 'created-config' });
        if (url.endsWith('/access-rules') && method === 'POST')
          return json({ id: 'created-rule' });
        if (url.endsWith('/approval-requests/call-1'))
          return json(opts.approval);
        if (url.includes('/api/v1/tools/registry')) {
          if (opts.registryFailure) return json({}, 403);
          if (method === 'POST') {
            const state = JSON.parse(String(init?.body)).state;
            if (opts.registry?.[0]) opts.registry[0].state = state;
            return json(opts.registry?.[0]);
          }
          const state = new URL(url, window.location.origin).searchParams.get(
            'state'
          );
          return json(
            (opts.registry ?? []).filter(
              (entry) => !state || entry.state === state
            )
          );
        }

        if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
          if (opts.toolsFail) {
            return json({ detail: 'boom' }, 500);
          }
          return json(opts.tools ?? []);
        }

        if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
          return json(opts.workflows ?? []);
        }

        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: opts.features ?? {} });
        }

        if (
          url.includes('/api/v1/policies/model-io-rules') &&
          method === 'GET'
        ) {
          return json({ rules: opts.modelIORules ?? [] });
        }

        if (
          url.endsWith('/api/v1/policies/model-io-rules') &&
          method === 'POST'
        ) {
          const body = init?.body ? JSON.parse(String(init.body)) : {};
          return json(body);
        }

        if (
          url.includes('/api/v1/policies/model-io-rules/') &&
          method === 'PUT'
        ) {
          const body = init?.body ? JSON.parse(String(init.body)) : {};
          return json(body);
        }

        if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
          return json({
            success: true,
            policy_name: 'imported',
            model_io_rules_applied: 1,
          });
        }

        if (url.includes('/api/v1/policies/export')) {
          const exportStatus = opts.exportStatus?.() ?? 200;
          if (exportStatus !== 200) {
            return json({ detail: 'Internal Server Error' }, exportStatus);
          }
          return new Response('version: "1.0"\n', {
            status: 200,
            headers: { 'Content-Type': 'application/x-yaml' },
          });
        }

        if (
          url.includes('/api/v1/policies/versions/') &&
          url.includes('/rollback') &&
          method === 'POST'
        ) {
          return json({
            success: true,
            message: 'preview',
            preview_only: true,
            changes: {
              summary: '1 change',
              has_changes: true,
              changes: { added: [], removed: [], modified: [] },
            },
          });
        }

        if (url.includes('/api/v1/policies/versions')) {
          if (opts.emptyVersions) {
            return json([]);
          }
          return json([
            {
              id: 'ver-1',
              version_number: 1,
              tag: null,
              description: 'Initial snapshot',
              created_at: '2026-06-01T10:00:00Z',
              created_by_user_id: '9f1d0f2e-0000-4000-8000-000000000009',
              is_active: true,
              snapshot_summary: {
                mcp_servers_count: 0,
                tools_count: 1,
                policies_count: 0,
              },
            },
          ]);
        }

        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });
  }

  const sampleTool = {
    name: 'search_issues',
    source: 'builtin',
    source_id: null,
    source_name: 'Built-in',
    is_enabled: true,
    approval_workflow_id: null,
    has_approval_condition: false,
    config_id: null,
  };

  const sampleWorkflow = {
    id: 'wf-1',
    name: 'Standard Approval',
    description: 'Requires one human approval',
    approval_type: 'standard',
    is_default: true,
    approvals_required: 1,
    timeout_seconds: 300,
  };

  async function openRulePage(href: string): Promise<ToolRulePage> {
    const url = new URL(href, location.origin);
    const [, , , source, tool, , rule] = url.pathname.split('/');
    const editor = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    editor.onAfterEnter({
      params: { source, tool, rule },
      searchParams: url.searchParams,
    } as RouterLocation);
    await waitUntil(() => editor.shadowRoot?.querySelector('h1'));
    return editor;
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    // The view now reads the cached profile before it fetches; a permission
    // set must not leak from one case into the next.
    invalidateApiCaches();
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  async function saveRule(
    editor: ToolRulePage,
    configId: string
  ): Promise<Record<string, unknown>> {
    const go = sinon.stub(Router, 'go');
    try {
      editor
        .shadowRoot!.querySelector<HTMLButtonElement>('.savebar .primary')!
        .click();
      await waitUntil(() => go.calledOnce);
      const request = fetchStub
        .getCalls()
        .find((call) =>
          String(call.args[0]).endsWith(
            '/tool-configurations/' + configId + '/access-rules'
          )
        );
      return JSON.parse(request!.args[1].body);
    } finally {
      go.restore();
    }
  }

  it('opens a stored rule for a retired tool with no schema', async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          ...sampleTool,
          config_id: 'configured',
          source: 'mcp',
          source_id: 'server-1',
          missing_tool: true,
          is_supported: false,
          schema: {},
          access_rules: [
            {
              id: 'stored',
              action: 'deny',
              is_enabled: true,
              condition_type: 'cel',
              condition_expression: 'args.limit > 10',
            },
          ],
        },
      ],
    });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/mcp-servers/server-1')
        )
      )
      .callsFake(async () => json({ id: 'server-1' }));
    const editor = await openRulePage(
      '/console/tools/server-1/search_issues/rules/stored'
    );
    expect(editor.shadowRoot!.querySelector('h1')!.textContent).to.equal(
      'Edit rule'
    );
    expect(
      editor.shadowRoot!.querySelector<HTMLTextAreaElement>(
        '.advanced textarea'
      )!.value
    ).to.equal('args.limit > 10');
  });

  it('ignores a preset or rule save that finishes after leaving the page', async () => {
    fetchStub = createFetchStub({
      tools: [{ ...sampleTool, config_id: 'configured', free_form_code: true }],
      workflows: [sampleWorkflow],
    });
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const create = fetchStub
      .withArgs(
        sinon.match((url: unknown) => String(url).endsWith('/access-rules'))
      )
      .returns(pending);
    const editor = await openRulePage(
      '/console/tools/builtin/search_issues/rules/new'
    );
    const root = editor.shadowRoot!;
    const preset = root.querySelector('code-rule-presets')!;
    const go = sinon.stub(Router, 'go');
    try {
      root.querySelector<HTMLButtonElement>('.savebar .primary')!.click();
      await waitUntil(() => create.calledOnce);
      editor.remove();
      preset.dispatchEvent(new CustomEvent('code-rules-added'));
      finish(json({ id: 'saved' }));
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(go.called).to.be.false;
    } finally {
      go.restore();
    }
  });

  it('creates a configuration before saving the first rule on a tool', async () => {
    fetchStub = createFetchStub({
      tools: [sampleTool],
      workflows: [sampleWorkflow],
    });
    const editor = await openRulePage(
      '/console/tools/builtin/search_issues/rules/new'
    );
    const payload = await saveRule(editor, 'created-config');
    const config = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/tool-configurations'));
    expect(JSON.parse(config!.args[1].body)).to.include({
      account_id: '',
      tool_name: sampleTool.name,
      tool_source: 'builtin',
    });
    expect(payload.expected_rule_ids).to.deep.equal([]);
    expect(payload.priority).to.equal(0);
  });

  it('drops before the target in either direction and saves the ordered snapshot', async () => {
    const rules = ['first', 'second', 'last'].map((id, priority) => ({
      id,
      priority,
      action: 'allow',
      is_enabled: true,
    }));
    fetchStub = createFetchStub({
      tools: [{ ...sampleTool, config_id: 'configured', access_rules: rules }],
      workflows: [sampleWorkflow],
    });
    const editor = await openRulePage(
      '/console/tools/builtin/search_issues/rules/new'
    );
    const root = editor.shadowRoot!;
    const dropBefore = async (index: number): Promise<void> => {
      const dataTransfer = new DataTransfer();
      root
        .querySelector('.order .current')!
        .dispatchEvent(new DragEvent('dragstart', { dataTransfer }));
      root
        .querySelectorAll('.order li')
        [index].dispatchEvent(new DragEvent('drop', { dataTransfer }));
      await editor.updateComplete;
    };
    await dropBefore(0);
    expect(
      root.querySelector('.order .current .position')!.textContent
    ).to.equal('1.');
    await dropBefore(3);
    expect(
      root.querySelector('.order .current .position')!.textContent
    ).to.equal('3.');
    const payload = await saveRule(editor, 'configured');
    expect(payload.priority).to.equal(2);
    expect(payload.expected_rule_ids).to.deep.equal([
      'first',
      'second',
      'last',
    ]);
  });

  it('reports the winning rule, then clears the replay when evaluation fails', async () => {
    fetchStub = createFetchStub({ tools: [sampleTool] });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).includes('/tools/recent-calls')
        )
      )
      .callsFake(async () => json([{ arguments: { label: 'open' } }]));
    const evaluate = fetchStub.withArgs(
      sinon.match((url: unknown) => String(url).endsWith('/policies/evaluate'))
    );
    evaluate.onFirstCall().callsFake(async () =>
      json({
        decision: 'require_approval',
        matched_rule: 'draft-1',
        checked_rules: [],
      })
    );
    evaluate
      .onSecondCall()
      .callsFake(async () => json({ detail: 'Evaluation unavailable' }, 422));
    const editor = await openRulePage(
      '/console/tools/builtin/search_issues/rules/new'
    );
    const preview =
      editor.shadowRoot!.querySelector('rule-call-preview')!.shadowRoot!;
    await waitUntil(() => preview.querySelector('.winner'));
    expect(preview.textContent).to.contain('This rule decided the call.');
    editor.shadowRoot!.querySelector<HTMLButtonElement>('.choice')!.click();
    await waitUntil(() => preview.querySelector('[role=alert]'));
    expect(preview.textContent).to.contain('Evaluation unavailable');
    expect(preview.querySelector('.winner')).to.equal(null);
  });

  it('opens the originating tool and drops only unchecked arguments', async () => {
    const original = location.href;
    history.replaceState(null, '', '?from_approval=call-1');
    try {
      fetchStub = createFetchStub({
        tools: [
          { ...sampleTool, config_id: 'cfg-1' },
          {
            ...sampleTool,
            config_id: 'cfg-2',
            access_rules: [{ id: 'rule-2', is_enabled: true, action: 'deny' }],
          },
        ],
        workflows: [sampleWorkflow],
        approval: {
          id: 'call-1',
          tool_name: sampleTool.name,
          tool_configuration_id: 'cfg-2',
          rule_context: { source: 'rule_evaluation_error', rule_id: 'rule-2' },
          tool_args: {
            amount: 0,
            label: 'a"b',
            _preloop_tool_origin: 'native',
            _permission_prompt_fingerprint: 'synthetic',
            _permission_prompt_consumed: true,
            _claude_tool_use_id: 'sample',
            _preloop_native_delivery_warning: 'warning',
          },
        },
      });
      await fixture<PoliciesView>(html`<policies-view></policies-view>`);
      await waitUntil(() =>
        location.pathname.endsWith('/builtin/search_issues/rules/new')
      );
      expect(new URL(location.href).searchParams.get('back')).to.equal(
        '/console/approval/call-1'
      );
      const editor = await openRulePage(location.href);
      const root = editor.shadowRoot!;
      const chips = Array.from(
        root.querySelectorAll('.pinned .chip b'),
        (el) => el.textContent
      );
      expect(chips).to.deep.equal(['amount', 'label']);
      expect(
        root.querySelector('.order .current .position')!.textContent
      ).to.equal('1.');
      root
        .querySelector<HTMLElement>('[aria-label="Remove condition 1"]')!
        .click();
      await editor.updateComplete;
      expect(
        root.querySelector<HTMLInputElement>('[aria-label="Value 1"]')!.value
      ).to.equal('a"b');
      expect(root.querySelectorAll('.row')).to.have.length(1);
      const payload = await saveRule(editor, 'cfg-2');
      expect(payload).to.include({
        before_approval_rule_id: 'rule-2',
        before_rule_action: 'deny',
        priority: 0,
      });
      expect(payload.expected_rule_ids).to.deep.equal(['rule-2']);
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('requires the originating native configuration even if an MCP tool has the same name', async () => {
    const original = location.href;
    history.replaceState(null, '', '?from_approval=call-1');
    try {
      fetchStub = createFetchStub({
        tools: [
          { ...sampleTool, config_id: 'mcp-1', name: 'Bash', source: 'mcp' },
        ],
        approval: {
          id: 'call-1',
          tool_name: 'Bash',
          tool_configuration_id: 'native-1',
          rule_context: { source: 'agent_permission_hook' },
          tool_args: { command: 'pwd' },
        },
      });
      const element = await fixture<PoliciesView>(
        html`<policies-view></policies-view>`
      );
      await waitUntil(() =>
        element.shadowRoot!.textContent!.includes(
          'The original tool or call arguments are unavailable.'
        )
      );
      expect(element.shadowRoot!.querySelector('.rule-dialog[open]')).to.equal(
        null
      );
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('explains who decides on demand and links to the workflow from the rule', async () => {
    fetchStub = createFetchStub({
      tools: [
        { ...sampleTool, config_id: 'cfg-1', approval_workflow_id: 'wf-1' },
      ],
      workflows: [sampleWorkflow],
    });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    const root = element.shadowRoot!;
    await waitUntil(() => !!root.querySelector('.access-rule-card'));
    const card = root.querySelector('.access-rule-card')!;
    const summary = card.querySelector('summary')!;
    expect(summary.textContent).to.contain('Who decides');
    expect(summary.textContent).to.contain('5m');
    expect(card.querySelector('approval-readiness')).to.equal(null);
    summary.click();
    await waitUntil(() => !!card.querySelector('approval-readiness'));
    expect(
      (card.querySelector('approval-readiness') as any).workflowId
    ).to.equal('wf-1');
    expect(root.querySelector('.rule-dialog[open]')).to.equal(null);
    const href = '/console/tools?tab=workflows&edit_workflow=wf-1';
    expect(card.querySelector('a')?.href).to.include(href);
    (card.querySelector('.access-rule-name') as HTMLElement).click();
    await waitUntil(() => !!root.querySelector('.rule-dialog[open]'));
    expect(
      root.querySelector('.rule-dialog sl-button[href]')?.getAttribute('href')
    ).to.equal(href);
    const select = root.querySelector(
      'sl-select[aria-label="Approval workflow"]'
    ) as HTMLSelectElement;
    expect(select.value).to.equal('wf-1');
    expect(
      select.querySelector('sl-option[value="wf-1"]')?.textContent?.trim()
    ).to.equal('Standard Approval');
  });

  it('keeps a retired tool rule visible with its server identity', async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          ...sampleTool,
          name: 'docs_preview',
          upstream_name: 'preview',
          source: 'mcp',
          source_name: 'Library',
          source_id: 'server-1',
          config_id: 'config-1',
          missing_tool: true,
          access_rules: [
            { id: 'rule-1', action: 'require_approval', is_enabled: true },
          ],
        },
        {
          ...sampleTool,
          name: 'docs_preview',
          upstream_name: 'preview',
          source: 'mcp',
          source_name: 'Library',
          source_id: 'server-1',
          managed_agent_name: 'Document reader',
          config_id: 'config-2',
          missing_tool: true,
          access_rules: [{ id: 'rule-2', action: 'deny', is_enabled: true }],
        },
      ],
    });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(
      () => !!element.shadowRoot?.querySelector('[data-rule-id="docs_preview"]')
    );
    const row = element.shadowRoot!.querySelector<HTMLElement>(
      '[data-rule-id="docs_preview"]'
    )!;
    expect(row.innerText.replace(/\s+/g, ' ')).to.contain(
      'Rule for a tool that no longer exists'
    );
    const scoped = element.shadowRoot!.querySelectorAll<HTMLElement>(
      '[data-rule-id="docs_preview"]'
    )[1];
    expect(scoped.textContent).to.contain('Document reader');
    expect((element as any)._toolAccessRules[1].toolValue).to.equal(
      JSON.stringify(['retired', 'config-2'])
    );
    row.click();
    await element.updateComplete;
    expect((element as any)._modelIOForm.toolName).to.equal(
      JSON.stringify(['retired', 'config-1'])
    );
  });

  it('fetches nothing when the viewer lacks view_policies', async () => {
    // B-P1: the gated view stayed connected behind the shell's
    // permission-denied and still fetched tools, workflows and rules.
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/auth/users/me')) {
          return json({
            username: 'viewer',
            email: 'viewer@example.com',
            email_verified: true,
            permissions: ['view_agents'],
          });
        }
        return json({ detail: `Unexpected: ${url}` }, 500);
      });

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(
      () => (element as any)._permissionDenied === true,
      'permission check did not resolve'
    );
    await element.updateComplete;

    const dataCalls = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter(
        (url) => url.includes('/api/') && !url.endsWith('/api/v1/auth/users/me')
      );
    expect(dataCalls).to.deep.equal([]);
    expect(element.shadowRoot?.querySelector('permission-denied')).to.exist;
    expect(element.shadowRoot?.querySelector('sl-tab-group')).to.equal(null);
  });

  it('loads when the viewer has view_policies', async () => {
    fetchStub = createFetchStub();
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/api/v1/auth/users/me')
        )
      )
      .callsFake(async () =>
        json({
          username: 'admin',
          email: 'admin@example.com',
          email_verified: true,
          permissions: ['view_policies'],
        })
      );

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    await element.updateComplete;

    expect((element as any)._permissionDenied).to.equal(false);
    const add = Array.from(
      element.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.includes('Add rule'))!;
    expect(add.hasAttribute('disabled')).to.be.true;
    add.click();
    expect((element as any)._showModelIODialog).to.be.false;
    expect(element.shadowRoot?.querySelector('sl-tab-group')).to.exist;
  });

  it('builds its rules from the rules index, not the full catalogue (#1695)', async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          name: 'create_issue',
          source: 'builtin',
          source_id: null,
          source_name: 'Built-in',
          is_enabled: true,
          approval_workflow_id: null,
          config_id: 'cfg-1',
          has_approval_condition: false,
          access_rules: [
            {
              id: 'rule-1',
              action: 'deny',
              condition_expression: 'args.x == 1',
              condition_type: 'simple',
              priority: 0,
              description: null,
              is_enabled: true,
              approval_workflow_id: null,
            },
          ],
        },
      ],
    });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    expect(urls.some((url) => url.endsWith('/api/v1/tools/rules'))).to.equal(
      true
    );
    expect(urls.some((url) => url.endsWith('/api/v1/tools'))).to.equal(false);
    expect((element as any)._toolAccessRules).to.have.length(1);
    expect((element as any)._toolAccessRules[0].toolName).to.equal(
      'create_issue'
    );
  });

  async function mountWithProfile(
    permissions: string[],
    features: Record<string, boolean>
  ): Promise<PoliciesView> {
    fetchStub = createFetchStub({ features });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/api/v1/auth/users/me')
        )
      )
      .callsFake(async () =>
        json({
          username: 'jane',
          email: 'jane@example.com',
          email_verified: true,
          permissions,
        })
      );
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    await element.updateComplete;
    return element;
  }

  it('hides the governance tab without the governance_review capability', async () => {
    const element = await mountWithProfile(['view_policies'], {});
    expect(
      element.shadowRoot!.querySelector('sl-tab[panel="governance"]')
    ).to.equal(null);
    expect(
      element.shadowRoot!.querySelector('sl-tab-panel[name="governance"]')
    ).to.equal(null);
  });

  it('normalizes an unavailable governance deep link before rendering copy', async () => {
    const originalUrl = window.location.pathname + window.location.search;
    try {
      history.replaceState({}, '', '/console/policies?tab=governance');
      const element = await mountWithProfile(['view_policies'], {
        governance_review: false,
      });
      expect(
        element.shadowRoot!.querySelector('sl-tab[panel="governance"]')
      ).to.equal(null);
      expect(
        element
          .shadowRoot!.querySelector('view-header')!
          .getAttribute('description')
      ).to.equal(
        'Instance rules for tool calls and model input and output. Unlisted MCP tools follow the policy defaults.'
      );
      expect((element as any)._activeTab).to.equal('rules');
      expect(element.shadowRoot!.querySelector('.rule-actions')).not.to.equal(
        null
      );
    } finally {
      history.replaceState({}, '', originalUrl);
    }
  });

  it('opens the Sensitive data tab from a compliance deep link', async () => {
    // protects=the redaction link on Settings > Compliance lands on its tab;
    // fails_when=?tab=sensitive-data is ignored; no_claim=tab contents.
    const originalUrl = window.location.pathname + window.location.search;
    try {
      history.replaceState({}, '', '/console/policies?tab=sensitive-data');
      const element = await mountWithProfile(['view_policies'], {});
      expect((element as any)._activeTab).to.equal('sensitive-data');
    } finally {
      history.replaceState({}, '', originalUrl);
    }
  });

  it('shows the governance tab, read only for view_policies members', async () => {
    const element = await mountWithProfile(['view_policies'], {
      governance_review: true,
    });
    const tab = element.shadowRoot!.querySelector('sl-tab[panel="governance"]');
    expect(tab?.textContent?.trim()).to.equal('AI usage policy');
    (element as any)._activeTab = 'governance';
    await element.updateComplete;
    const panel = element.shadowRoot!.querySelector('governance-policy-panel');
    expect(panel?.canManage).to.equal(false);
  });

  it('lets manage_policies members edit the governance policy', async () => {
    const element = await mountWithProfile(
      ['view_policies', 'manage_policies'],
      { governance_review: true }
    );
    (element as any)._activeTab = 'governance';
    await element.updateComplete;
    const panel = element.shadowRoot!.querySelector('governance-policy-panel');
    expect(panel?.canManage).to.equal(true);
    // Rule actions edit the tool-call policy, not this document.
    expect(element.shadowRoot!.querySelector('.rule-actions')).to.equal(null);
    (element as any)._activeTab = 'rules';
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('.rule-actions')).not.to.equal(
      null
    );
    (element as any)._activeTab = 'governance';
    await element.updateComplete;
    expect(
      element
        .shadowRoot!.querySelector('view-header')!
        .getAttribute('description')
    ).to.contain('weekly review');
  });

  it('renders the Policies header and tabs after load', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(() => !(element as any)._loading, 'still loading');
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header?.getAttribute('headerText')).to.equal('Policies');
    expect(element.shadowRoot?.textContent).to.contain('Describe a change');
    expect(element.shadowRoot?.querySelector('sl-tab-group')).to.exist;
  });

  it('shows the empty rules state when nothing is configured', async () => {
    fetchStub = createFetchStub({ tools: [] });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(() => !(element as any)._loading, 'still loading');
    await element.updateComplete;

    // The shared empty panel: same look as every other empty list.
    const state = element.shadowRoot?.querySelector('table-state');
    expect(state?.getAttribute('heading')).to.equal('No rules yet');
    expect(state?.getAttribute('kind')).to.equal('empty');
    expect(element.shadowRoot?.querySelector('table-pagination')).to.equal(
      null
    );
  });

  it('pages the rule cards at the chosen page size', async () => {
    fetchStub = createFetchStub({});
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    const rules = Array.from({ length: 23 }, (_, i) => ({ key: `r${i}` }));
    const view = element as any;
    // 25 is the default (F-05); the paging arithmetic is checked at 10.
    view._rulePageSize = 10;
    expect(view.rulesOnPage(rules).map((r: any) => r.key)).to.deep.equal(
      rules.slice(0, 10).map((r) => r.key)
    );
    view._rulePage = 2;
    expect(view.rulesOnPage(rules).map((r: any) => r.key)).to.deep.equal([
      'r20',
      'r21',
      'r22',
    ]);
    // A page past the end (rules deleted) shows the last page.
    view._rulePage = 9;
    expect(view.rulesOnPage(rules)).to.have.length(3);
    // The pager is told the same clamped page the cards use.
    expect(view.rulePageOf(rules.length)).to.equal(2);
  });

  it('does not loop fetching versions when the list is empty', async () => {
    // Regression: renderPolicyFilesTab() used to call loadVersions() whenever
    // _versions was empty, so an empty response retriggered the fetch on every
    // render (infinite loop). It must now fetch versions at most once.
    fetchStub = createFetchStub({ emptyVersions: true });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(() => !(element as any)._loading, 'still loading');
    expect(element.shadowRoot!.querySelector('.policy-files-container')).to.be
      .null;
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/policies/versions'))
    ).to.be.false;
    element
      .shadowRoot!.querySelector<HTMLElement>('sl-tab[panel="files"]')!
      .click();
    await waitUntil(() => (element as any)._versionsLoaded);
    // Force a few extra render cycles; an unfixed component would refetch here.
    for (let i = 0; i < 3; i++) {
      (element as any).requestUpdate();
      await element.updateComplete;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));

    const versionCalls = fetchStub
      .getCalls()
      .filter((c) => String(c.args[0]).includes('/api/v1/policies/versions'));
    expect(versionCalls.length).to.equal(1);
    expect((element as any)._versionsLoaded).to.be.true;
  });

  it('lists an explicit tool rule without rebuilding the tool catalog', async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          ...sampleTool,
          config_id: 'cfg-1',
          approval_workflow_id: 'wf-1',
        },
      ],
    });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(
      () => (element as any)._toolAccessRules?.length === 1,
      'tool access rules did not build'
    );
    await element.updateComplete;

    expect((element as any)._toolAccessRules[0].toolName).to.equal(
      'search_issues'
    );
    expect(element.shadowRoot?.textContent).to.contain('search_issues');
    expect(element.shadowRoot?.textContent).to.not.contain(
      'No tools configured'
    );
  });

  it('counts an enabled MCP config with no rules under its default until a rule is added', async () => {
    const mcp = {
      ...sampleTool,
      name: 'read_record',
      source: 'mcp',
      source_name: 'Records',
      source_id: 'records',
      config_id: 'cfg-1',
      access_rules: [] as Array<Record<string, unknown>>,
    };
    fetchStub = createFetchStub({
      tools: [
        mcp,
        {
          ...mcp,
          name: 'write_record',
          config_id: 'cfg-2',
          approval_workflow_id: 'wf-1',
        },
        {
          ...mcp,
          name: 'remove_record',
          config_id: 'cfg-3',
          is_enabled: false,
        },
        { ...sampleTool, config_id: 'builtin-config' },
        {
          ...sampleTool,
          source: 'agent',
          name: 'native_tool',
          config_id: 'agent-config',
        },
      ],
    });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) => String(url).includes('/policies/export'))
      )
      .callsFake(
        async () =>
          new Response('version: "1.0"\ndefaults:\n  unknown_tools: deny\n')
      );
    const create = fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).endsWith('/tool-configurations/cfg-1/access-rules')
        ),
        sinon.match.has('method', 'POST')
      )
      .callsFake(async (_url: unknown, init: RequestInit) => {
        const rule = { ...JSON.parse(String(init.body)), id: 'explicit-rule' };
        mcp.access_rules = [rule];
        return json(rule);
      });

    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    const root = element.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-server="records"]'));
    const group = root.querySelector<HTMLButtonElement>(
      '[data-server="records"]'
    )!;
    expect(group.textContent).to.contain(
      '3 tools · 1 require approval · 0 allowed · 1 denied · 1 disabled'
    );
    group.click();
    await element.updateComplete;
    expect(
      root
        .querySelector('.access-rules-list')
        ?.previousElementSibling?.textContent?.trim()
    ).to.equal('2 of 2 rules');
    expect(root.querySelector('[data-rule-id="write_record"]')).to.exist;
    expect(root.querySelector('[data-rule-id="remove_record"]')).to.exist;
    const view = element as any;
    expect(
      view._toolAccessRules.map((rule: { toolName: string }) => rule.toolName)
    ).to.include.members(['search_issues', 'native_tool']);
    view._ruleQuery = 'read_record';
    for (const decision of ['allow', 'deny']) {
      view._ruleDecision = decision;
      await element.updateComplete;
      expect(
        root.querySelector('table-state')?.getAttribute('heading')
      ).to.equal('No matching rules');
    }

    view.openModelIODialog();
    view._chooseTarget('tool');
    view._chooseScope('every');
    view._patchModelIOForm({
      ruleType: 'tool',
      toolName: JSON.stringify(['records', 'read_record']),
      action: 'allow',
    });
    await view.saveToolRuleFromForm();
    expect(create.calledOnce).to.be.true;
    view._ruleDecision = 'allow';
    await element.updateComplete;
    expect(
      root.querySelector('[data-rule-id="read_record"] [data-action="allow"]')
    ).to.exist;
    root
      .querySelector<HTMLButtonElement>('[data-testid="all-servers"]')!
      .click();
    await element.updateComplete;
  });

  it("folds each rule card's actions into one row menu (B-P2)", async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          ...sampleTool,
          config_id: 'cfg-1',
          access_rules: [
            {
              id: 'ar-1',
              action: 'deny',
              approval_workflow_id: null,
              condition_expression: 'args.amount > 100',
              condition_type: 'cel',
              is_enabled: true,
              priority: 100,
              description: 'Big payments',
            },
          ],
        },
      ],
      modelIORules: [
        {
          id: 'block-pii',
          target: 'model.request',
          enabled: true,
          detectors: { pii: true },
          conditions: [{ expression: 'pii.found', action: 'deny' }],
        },
      ],
    });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(
      () =>
        element.shadowRoot?.querySelectorAll('.access-rule-card').length === 2,
      'rule cards did not render'
    );
    await element.updateComplete;

    const cards = Array.from(
      element.shadowRoot?.querySelectorAll('.access-rule-card') || []
    );
    for (const card of cards) {
      // One kebab, no per-card Delete button shouting from the row.
      expect(card.querySelectorAll('sl-dropdown').length).to.equal(1);
      expect(card.querySelectorAll('sl-button').length).to.equal(0);

      const items = Array.from(card.querySelectorAll('sl-menu-item')).map(
        (item) => (item.textContent || '').trim()
      );
      expect(items).to.deep.equal(['Edit', 'Disable', 'Delete']);
      // Destructive last, and the only coloured item.
      expect(
        card
          .querySelector('sl-menu-item:last-of-type')
          ?.classList.contains('menu-danger')
      ).to.be.true;
    }
  });

  describe('rules as hairline rows (U-04, F-05)', () => {
    const fixtureRules = () =>
      createFetchStub({
        tools: [
          {
            ...sampleTool,
            config_id: 'cfg-1',
            access_rules: [
              {
                id: 'ar-1',
                action: 'deny',
                approval_workflow_id: null,
                condition_expression: 'args.amount > 100',
                condition_type: 'cel',
                is_enabled: true,
                priority: 100,
                description: 'Big payments',
              },
            ],
          },
        ],
        modelIORules: [
          {
            id: 'block-pii',
            target: 'model.request',
            enabled: false,
            detectors: { pii: true },
            conditions: [{ expression: 'pii.found', action: 'deny' }],
          },
          {
            id: 'ask-on-injection',
            target: 'model.request',
            enabled: true,
            detectors: { injection: true },
            conditions: [
              {
                expression: 'injection.score > 0.8',
                action: 'require_approval',
              },
            ],
          },
        ],
      });

    async function mountRules(): Promise<PoliciesView> {
      fetchStub = fixtureRules();
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(
        () =>
          element.shadowRoot?.querySelectorAll('.access-rule-card').length ===
          3,
        'rule rows did not render'
      );
      await element.updateComplete;
      return element;
    }

    it('draws a decision as a tinted chip, not a painted pill', async () => {
      const element = await mountRules();
      const badges = Array.from(
        element.shadowRoot!.querySelectorAll('.access-rule-card sl-badge')
      );
      expect(badges.length).to.be.greaterThan(0);
      for (const badge of badges) {
        expect(badge.classList.contains('chip'), badge.textContent!).to.be.true;
      }
      // No gray header band inside a row.
      const header = element.shadowRoot!.querySelector(
        '.access-rule-header'
      ) as HTMLElement;
      expect(getComputedStyle(header).backgroundColor).to.equal(
        'rgba(0, 0, 0, 0)'
      );
      // Enabled is the default and says nothing; Disabled says so and dims.
      const disabled = element.shadowRoot!.querySelector(
        '[data-rule-id="block-pii"]'
      ) as HTMLElement;
      expect(disabled.classList.contains('is-disabled')).to.be.true;
      expect(element.shadowRoot!.textContent).to.not.match(/\bEnabled\b/);
    });

    it('filters model rules using the Redact decision option', async () => {
      const element = await mountRules();
      const view = element as any;
      view._modelIORules = [
        ...view._modelIORules,
        {
          id: 'mask',
          target: 'model.request',
          enabled: true,
          conditions: [{ expression: 'true', action: 'redact' }],
        },
      ];
      const filter = element.shadowRoot!.querySelector<any>(
        '[data-testid="rule-decision"]'
      )!;
      expect(filter.querySelector('sl-option[value=redact]')).to.exist;
      filter.value = 'redact';
      filter.dispatchEvent(new Event('sl-change'));
      await element.updateComplete;
      expect(
        Array.from(
          element.shadowRoot!.querySelectorAll('.access-rule-card')
        ).map((row) => row.getAttribute('data-rule-id'))
      ).to.deep.equal(['mask']);
    });

    it('filters rules by text and by decision, 25 to a page', async () => {
      const element = await mountRules();
      expect((element as any)._rulePageSize).to.equal(25);
      (element as any)._ruleQuery = 'injection';
      await element.updateComplete;
      let ids = Array.from(
        element.shadowRoot!.querySelectorAll('.access-rule-card')
      ).map((row) => row.getAttribute('data-rule-id'));
      expect(ids).to.deep.equal(['ask-on-injection']);
      (element as any)._ruleQuery = '';
      (element as any)._ruleDecision = 'deny';
      await element.updateComplete;
      ids = Array.from(
        element.shadowRoot!.querySelectorAll('.access-rule-card')
      ).map((row) => row.getAttribute('data-rule-id'));
      expect(ids.sort()).to.deep.equal(['block-pii', 'search_issues']);
      expect(element.shadowRoot!.querySelector('[data-testid="rule-search"]'))
        .to.exist;
      expect(element.shadowRoot!.querySelector('[data-testid="rule-decision"]'))
        .to.exist;
    });
  });

  it('browses server coverage at scale and finds rules by server name', async () => {
    const tools = Array.from({ length: 270 }, (_, i) => ({
      ...sampleTool,
      name: `record_${i}`,
      source: 'mcp',
      source_name: 'Records',
      source_id: 'server-1',
      config_id: i < 143 ? `config-${i}` : null,
      access_rules:
        i < 143
          ? [
              {
                id: `rule-${i}`,
                action: 'require_approval',
                is_enabled: true,
              },
            ]
          : [],
    }));
    fetchStub = createFetchStub({ tools });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => (element as any)._toolAccessRules.length === 143);
    const root = element.shadowRoot!;
    const server = root.querySelector<HTMLButtonElement>(
      '[data-server="server-1"]'
    );
    expect(server).to.exist;
    expect(server!.innerText).to.contain('143 require approval');
    expect(server!.innerText).to.contain('127 allowed');
    expect(server!.innerText).to.contain('0 denied');
    expect(root.querySelectorAll('.access-rule-card')).to.have.length(0);
    server!.click();
    await element.updateComplete;
    expect(root.querySelectorAll('.access-rule-card')).to.have.length(25);
    expect(new URL(location.href).searchParams.get('server')).to.equal(
      'server-1'
    );
    root
      .querySelector<HTMLButtonElement>('[data-testid="all-servers"]')!
      .click();
    await element.updateComplete;
    expect(new URL(location.href).searchParams.has('server')).to.be.false;
    const search = root.querySelector<HTMLInputElement>(
      '[data-testid="rule-search"]'
    )!;
    search.value = 'records';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await element.updateComplete;
    expect(root.querySelector('[data-rule-id="record_0"]')).to.exist;
    expect(root.querySelector('.rule-results')?.textContent).to.contain(
      'All servers · 143 of 143 rules'
    );
    search.value = 'absent';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await element.updateComplete;
    expect(root.querySelector('.rule-results')?.textContent).to.contain(
      'All servers · 0 of 143 rules'
    );
    expect(root.querySelector('table-state')?.getAttribute('heading')).to.equal(
      'No matching rules'
    );
  });

  it('shows the saved server settings at a server link, even with an unsaved draft', async () => {
    const old = location.href;
    history.replaceState(null, '', '?server=server-1');
    try {
      fetchStub = createFetchStub({
        tools: [
          {
            ...sampleTool,
            source: 'mcp',
            source_id: 'server-1',
            source_name: 'Records',
          },
        ],
      });
      const element = await fixture<PoliciesView>(
        html`<policies-view></policies-view>`
      );
      await waitUntil(
        () =>
          element.shadowRoot?.querySelector('.source-heading')?.textContent ===
          'Records'
      );
      const view = element as any;
      view._onYamlDraftInput(
        'version: "1.0"\ndefaults:\n  unknown_tools: deny\n'
      );
      await element.updateComplete;
      expect(
        element.shadowRoot!.querySelector('.coverage-counts')!.textContent
      ).to.contain('1 allowed');
      expect(
        element.shadowRoot!.querySelector('.policy-defaults summary')!
          .textContent
      ).to.contain('Deny (draft)');
      view._savedDefaults = { require_approval_for_new_tools: true };
      expect(view._savedToolFallback()).to.equal('default');
      view._savedDefaults = null;
      expect(view._savedToolFallback()).to.equal('default');
      view._savedDefaults = {
        unknown_tools: 'require_approval',
        default_approval_workflow: 'Missing',
      };
      expect(view._savedToolFallback()).to.equal('deny');
      view._approvalPolicies = [{ name: 'Manual' }];
      view._savedDefaults.default_approval_workflow = 'Manual';
      expect(view._savedToolFallback()).to.equal('require_approval');
    } finally {
      history.replaceState(null, '', old);
    }
  });

  it('keeps policy viewers without manage_tools on the rules list', async () => {
    fetchStub = createFetchStub({
      tools: [
        {
          ...sampleTool,
          config_id: 'cfg',
          access_rules: [{ id: 'one', action: 'deny', is_enabled: true }],
        },
      ],
    });
    fetchStub
      .withArgs(
        sinon.match((url: unknown) => String(url).endsWith('/auth/users/me'))
      )
      .callsFake(async () => json({ permissions: ['view_policies'] }));
    const go = sinon.stub(Router, 'go');
    try {
      const element = await fixture<PoliciesView>(
        html`<policies-view></policies-view>`
      );
      const root = element.shadowRoot!;
      await waitUntil(() =>
        root.querySelector('[data-rule-id="search_issues"]')
      );
      root
        .querySelector<HTMLElement>('[data-rule-id="search_issues"]')!
        .click();
      await element.updateComplete;
      expect(go.called).to.be.false;
      expect(root.querySelector('[data-rule-id="search_issues"]')).to.exist;
    } finally {
      go.restore();
    }
  });

  it('opens the editor for an existing rule by id across same-name tools', async () => {
    const old = location.href;
    history.replaceState(null, '', '?rule=second');
    try {
      fetchStub = createFetchStub({
        workflows: [sampleWorkflow],
        tools: ['first', 'second'].map((id) => ({
          ...sampleTool,
          source: 'mcp',
          source_id: id,
          source_name: id,
          config_id: `config-${id}`,
          access_rules: [
            {
              id,
              action: 'require_approval',
              is_enabled: true,
              approval_workflow_id: sampleWorkflow.id,
            },
          ],
        })),
      });
      const go = sinon.stub(Router, 'go');
      try {
        const element = await fixture<PoliciesView>(
          html`<policies-view></policies-view>`
        );
        await waitUntil(() => go.calledOnce);
        expect(String(go.firstCall.args[0])).to.include(
          '/second/search_issues/rules/second?'
        );
        (element as any).onAfterEnter({
          searchParams: new URLSearchParams('rule=first'),
        });
        expect(String(go.lastCall.args[0])).to.include(
          '/first/search_issues/rules/first?'
        );
      } finally {
        go.restore();
      }
    } finally {
      history.replaceState(null, '', old);
    }
  });

  for (const expression of [
    '  record_id == "example.contains(value)"  ',
    ' TRUE ',
  ]) {
    it(`keeps the original expression and evaluator on action-only Policies edits (${expression.trim()})`, async () => {
      const rule = {
        id: 'stored-rule',
        action: 'deny',
        is_enabled: true,
        condition_expression: expression,
        condition_type: 'simple',
      };
      fetchStub = createFetchStub({
        tools: [
          { ...sampleTool, config_id: 'configured', access_rules: [rule] },
        ],
      });
      fetchStub
        .withArgs(
          sinon.match((url: unknown) =>
            String(url).endsWith('/access-rules/stored-rule')
          )
        )
        .callsFake(async () => json(rule));
      const element = await fixture<PoliciesView>(
        html`<policies-view></policies-view>`
      );
      const root = element.shadowRoot!;
      await waitUntil(() =>
        root.querySelector('[data-rule-id="search_issues"]')
      );
      const go = sinon.stub(Router, 'go');
      let href: string;
      try {
        root
          .querySelector<HTMLElement>('[data-rule-id="search_issues"]')!
          .click();
        href = String(go.firstCall.args[0]);
      } finally {
        go.restore();
      }
      const editor = await openRulePage(href);
      editor
        .shadowRoot!.querySelectorAll<HTMLButtonElement>('.choice')[0]
        .click();
      await editor.updateComplete;
      editor
        .shadowRoot!.querySelector<HTMLButtonElement>('.savebar .primary')!
        .click();
      const request = () =>
        fetchStub
          .getCalls()
          .find(
            (call) =>
              String(call.args[0]).endsWith('/access-rules/stored-rule') &&
              call.args[1]?.method === 'PUT'
          );
      await waitUntil(request);
      expect(JSON.parse(request()!.args[1].body)).to.include({
        action: 'allow',
        condition_expression: expression,
        condition_type: 'simple',
      });
    });
  }

  it('loads approval workflows into state', async () => {
    fetchStub = createFetchStub({ workflows: [sampleWorkflow] });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(
      () => (element as any)._approvalPolicies?.length === 1,
      'workflows did not load'
    );
    await element.updateComplete;

    expect((element as any)._approvalPolicies[0].name).to.equal(
      'Standard Approval'
    );
  });

  it('renders an error alert when loading fails', async () => {
    fetchStub = createFetchStub({ toolsFail: true });
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;

    await waitUntil(
      () => (element as any)._error !== null,
      'error did not appear'
    );
    await element.updateComplete;

    expect((element as any)._error).to.be.a('string');
    expect(element.shadowRoot?.querySelector('sl-alert[variant="danger"]')).to
      .exist;
  });

  it('saves a model.request deny rule from the form and reloads it', async () => {
    const stored: unknown[] = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/auth/users/me')) return json({ permissions: null });
        if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
          return json([]);
        }
        if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
          return json([sampleWorkflow]);
        }
        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: {} });
        }
        if (url.includes('/api/v1/policies/versions')) {
          return json([]);
        }
        if (url.includes('/api/v1/policies/export')) {
          return new Response('version: "1.0"\n', { status: 200 });
        }
        if (
          url.includes('/api/v1/policies/model-io-rules') &&
          method === 'GET'
        ) {
          return json({ rules: stored });
        }
        if (
          url.endsWith('/api/v1/policies/model-io-rules') &&
          method === 'POST'
        ) {
          const body = init?.body ? JSON.parse(String(init.body)) : {};
          stored.splice(0, stored.length, body);
          return json(body);
        }
        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');

    (element as any).openModelIODialog();
    (element as any)._chooseTarget('model.request');
    (element as any)._applyPreset('block-pii-prompts');
    (element as any)._modelIOForm = {
      ...(element as any)._modelIOForm,
      id: 'deny-pii',
      ruleType: 'model',
      target: 'model.request',
      action: 'deny',
      expression: 'pii.found == true',
      detectPii: true,
    };
    await (element as any).saveModelIORule();
    await waitUntil(
      () => (element as any)._modelIORules?.length === 1,
      'rule did not reload'
    );
    await element.updateComplete;

    expect((element as any)._modelIORules[0].id).to.equal('deny-pii');
    expect((element as any)._modelIORules[0].target).to.equal('model.request');
    expect((element as any)._modelIORules[0].conditions[0].action).to.equal(
      'deny'
    );
    expect(element.shadowRoot?.textContent).to.contain('deny-pii');
  });

  it('shows a YAML-imported model.response require_approval rule in the list', async () => {
    const importedRule = {
      id: 'approve-flagged',
      target: 'model.response',
      enabled: true,
      approval_workflow: 'Standard Approval',
      detectors: { moderation: true },
      conditions: [
        {
          expression: 'moderation.flagged == true',
          action: 'require_approval',
        },
      ],
    };
    const stored: unknown[] = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
          return json([]);
        }
        if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
          return json([sampleWorkflow]);
        }
        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: {} });
        }
        if (url.includes('/api/v1/policies/versions')) {
          return json([]);
        }
        if (url.includes('/api/v1/policies/export')) {
          return new Response('version: "1.0"\n', { status: 200 });
        }
        if (
          url.includes('/api/v1/policies/model-io-rules') &&
          method === 'GET'
        ) {
          return json({ rules: stored });
        }
        if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
          stored.splice(0, stored.length, importedRule);
          return json({
            success: true,
            policy_name: 'imported',
            model_io_rules_applied: 1,
          });
        }
        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    expect((element as any)._modelIORules).to.have.length(0);

    (element as any)._pendingFile = new File(
      ['model_io:\n  - id: approve-flagged\n'],
      'policies.yaml',
      { type: 'application/x-yaml' }
    );
    await (element as any).applyPolicyFile();
    await waitUntil(
      () => (element as any)._modelIORules?.length === 1,
      'imported rule did not appear'
    );
    await element.updateComplete;

    expect((element as any)._modelIORules[0].id).to.equal('approve-flagged');
    expect((element as any)._modelIORules[0].target).to.equal('model.response');
    expect((element as any)._modelIORules[0].conditions[0].action).to.equal(
      'require_approval'
    );
    expect(element.shadowRoot?.textContent).to.contain('approve-flagged');
    const badge = element.shadowRoot?.querySelector(
      '[data-rule-id="approve-flagged"] sl-badge[data-action]'
    );
    // Sentence case and amber, never raw snake_case.
    expect(badge?.textContent?.trim()).to.equal('Require approval');
    expect(badge?.getAttribute('variant')).to.equal('warning');
  });

  it('shows a unified YAML diff from Describe a change and Save applies', async () => {
    const current = 'version: "1.0"\nmetadata:\n  name: current';
    const generated = 'version: "1.0"\nmetadata:\n  name: edited';
    let uploaded = false;
    let previewed = false;
    let uploadBeforeDiff = false;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
          return json([]);
        }
        if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
          return json([]);
        }
        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: {} });
        }
        if (url.includes('/api/v1/policies/versions')) {
          return json([]);
        }
        if (url.includes('/api/v1/policies/model-io-rules')) {
          return json({ rules: [] });
        }
        if (url.includes('/api/v1/policies/export')) {
          return new Response(current, { status: 200 });
        }
        if (url.endsWith('/api/v1/policies/generate') && method === 'POST') {
          return json({ yaml: generated, warnings: [] });
        }
        if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
          previewed = true;
          return json({
            summary: '1 modified',
            has_changes: true,
            changes: { added: [], removed: [], modified: [] },
          });
        }
        if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
          if (!previewed) {
            uploadBeforeDiff = true;
          }
          uploaded = true;
          return json({ success: true, policy_name: 'edited' });
        }
        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    (element as any)._showGenerateDialog = true;
    await element.updateComplete;

    const dialog = element.shadowRoot?.querySelector(
      'policy-generate-dialog'
    ) as any;
    expect(dialog).to.exist;
    dialog._prompt = 'rename the policy';
    dialog.requestUpdate();
    await dialog.updateComplete;
    await dialog._generate();
    await dialog.updateComplete;

    expect(dialog._unifiedDiff).to.contain('--- a/policies.yaml');
    expect(uploaded).to.be.false;

    dialog._discard();
    await dialog.updateComplete;
    expect(uploaded).to.be.false;
    expect(dialog._generatedYaml).to.equal('');

    dialog._prompt = 'rename the policy';
    await dialog._generate();
    await dialog.updateComplete;
    await dialog._applyPolicy();
    await waitUntil(() => uploaded, 'Save did not apply');
    // One Save: the plain-words summary is the review, no second diff.
    expect((element as any)._showDiffDialog).to.be.false;
    expect(uploaded).to.be.true;
    expect(uploadBeforeDiff).to.be.false;
    await waitUntil(
      () => (element as any)._showGenerateDialog === false,
      'dialog stayed open'
    );
  });

  it('saves the Sensitive data tab through the policy diff and upload path', async () => {
    let uploadedYaml = '';
    let previewed = false;
    const agentUrls: string[] = [];
    let agentsFail = false;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (
          url.endsWith('/api/v1/tools/rules') ||
          url.endsWith('/api/v1/approval-workflows')
        ) {
          return json([]);
        }
        if (url.includes('/api/v1/features')) {
          return json({ plugins: [], features: {} });
        }
        if (url.includes('/api/v1/policies/model-io-rules')) {
          return json({ rules: [] });
        }
        if (
          url.includes('/api/v1/policies/versions') ||
          url.includes('/api/v1/mcp-servers')
        ) {
          return json([]);
        }
        if (url.includes('/api/v1/agents')) {
          agentUrls.push(url);
          if (agentsFail) return json({ detail: 'boom' }, 500);
          // Mirrors the endpoint: le=100 on limit.
          const limit = Number(
            new URL(url, location.origin).searchParams.get('limit')
          );
          if (limit > 100) return json({ detail: 'limit too large' }, 422);
          return json({
            items: [{ id: 'agent-1', display_name: 'Billing bot' }],
          });
        }
        if (url.includes('/sensitive-data/types')) {
          return json({
            types: [
              {
                id: 'email',
                label: 'Email addresses',
                description: 'Mailbox addresses.',
                example: 'a@example.com',
                locales: [],
                checksum: false,
                builtin: true,
              },
            ],
            default_types: ['email'],
          });
        }
        if (url.includes('/api/v1/policies/export')) {
          return new Response('version: "1.0"\nmetadata:\n  name: live\n', {
            status: 200,
          });
        }
        if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
          previewed = true;
          return json({
            summary: '1 modified',
            has_changes: true,
            changes: { added: [], removed: [], modified: [] },
          });
        }
        if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
          uploadedYaml = await (
            (init!.body as FormData).get('file') as File
          ).text();
          return json({ success: true, policy_name: 'live' });
        }
        return json({ detail: `Unhandled: ${method} ${url}` }, 500);
      });

    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    // The agent picker loads within the endpoint's page cap, and a failed
    // load is shown rather than leaving the picker silently empty.
    (element as any)._activeTab = 'sensitive-data';
    agentsFail = true;
    await (element as any)._loadSensitiveOptions();
    await element.updateComplete;
    const failedPanel = element.shadowRoot!.querySelector(
      'sensitive-data-panel'
    )!;
    await failedPanel.updateComplete;
    expect(
      failedPanel.shadowRoot!.querySelector(
        '[data-testid="sensitive-options-error"]'
      )?.textContent
    ).to.contain('Could not load the agents list');
    agentsFail = false;
    await (element as any)._loadSensitiveOptions();
    await element.updateComplete;
    expect(agentUrls.every((url) => url.includes('limit=100'))).to.be.true;
    expect((element as any)._sensitiveAgents).to.deep.equal([
      { id: 'agent-1', name: 'Billing bot' },
    ]);
    expect((element as any)._sensitiveOptionsError).to.equal('');
    const tab = element.shadowRoot!.querySelector(
      'sl-tab[panel="sensitive-data"]'
    );
    expect(tab?.textContent?.trim()).to.equal('Sensitive data');
    const panel = element.shadowRoot!.querySelector('sensitive-data-panel')!;
    await waitUntil(() => panel.shadowRoot!.querySelector('#type-email'));
    panel.shadowRoot!.querySelector<HTMLInputElement>('#type-email')!.click();
    await panel.updateComplete;
    panel
      .shadowRoot!.querySelector<HTMLInputElement>(
        'input[name="action-email"][value="redact"]'
      )!
      .click();
    await panel.updateComplete;
    panel
      .shadowRoot!.querySelector<HTMLButtonElement>(
        '[data-testid="sensitive-save"]'
      )!
      .click();
    await waitUntil(
      () => (element as any)._showDiffDialog === true,
      'Save did not open the diff dialog'
    );
    expect(previewed).to.be.true;
    expect(uploadedYaml).to.equal('');
    await element.updateComplete;
    // The diff dialog must not live inside the (hidden) YAML tab panel.
    const openDialog = element.shadowRoot!.querySelector('sl-dialog[open]');
    expect(openDialog).to.exist;
    expect(openDialog!.closest('sl-tab-panel')).to.equal(null);
    await (element as any).applyPolicyFile();
    expect(uploadedYaml).to.contain('name: live');
    expect(uploadedYaml).to.contain('id: console-redact');
    expect(uploadedYaml).to.contain('"on":');
    expect(uploadedYaml).to.contain('action: redact');
  });

  describe('YAML tab', () => {
    /**
     * Minimal stub focused on the YAML editor: the export is the seed, and
     * /validate decides whether /upload is ever reached.
     */
    function createYamlStub(
      opts: { valid?: boolean; exportOk?: boolean } = {}
    ) {
      const calls = { uploaded: false, validated: 0, previewed: 0 };
      const stub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
            return json([]);
          }
          if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
            return json([]);
          }
          if (url.includes('/api/v1/features')) {
            return json({ plugins: [], features: {} });
          }
          if (url.includes('/api/v1/policies/model-io-rules')) {
            return json({ rules: [] });
          }
          if (url.includes('/api/v1/policies/versions')) {
            return json([]);
          }
          if (url.includes('/api/v1/policies/export')) {
            if (opts.exportOk === false) {
              return json({ detail: 'export unavailable' }, 500);
            }
            return new Response('version: "1.0"\nmetadata:\n  name: live\n', {
              status: 200,
            });
          }
          if (url.endsWith('/api/v1/policies/validate') && method === 'POST') {
            calls.validated += 1;
            if (opts.valid === false) {
              return json({
                is_valid: false,
                errors: [
                  { path: '$.tools[0]', message: 'Unknown action "banish"' },
                ],
                warnings: [],
              });
            }
            return json({ is_valid: true, errors: [], warnings: [] });
          }
          if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
            calls.previewed += 1;
            return json({
              summary: '1 change',
              has_changes: true,
              changes: {
                added: [],
                removed: [],
                modified: [{ type: 'modified', category: 'tools', name: 'x' }],
              },
            });
          }
          if (url.endsWith('/api/v1/policies/upload') && method === 'POST') {
            calls.uploaded = true;
            return json({ success: true, policy_name: 'live' });
          }
          return json({ detail: `Unhandled: ${method} ${url}` }, 500);
        });
      return { stub, calls };
    }

    it('simulates the unsaved YAML draft when the capability is present', async () => {
      const { stub } = createYamlStub();
      fetchStub = stub;
      const element = await fixture<PoliciesView>(
        html`<policies-view></policies-view>`
      );
      await waitUntil(() => !(element as any)._loading);
      const view = element as any;
      view._activeTab = 'files';
      view._features = { policy_simulation: true };
      view._yamlDraft = 'version: "1.0"\nmetadata:\n  name: unsaved\n';
      await element.updateComplete;
      const simulate = Array.from(
        element.shadowRoot!.querySelectorAll('.yaml-editor-actions sl-button')
      ).find((button) =>
        button.textContent!.includes('Simulate')
      ) as HTMLElement;
      expect(simulate).to.exist;
      simulate.click();
      await element.updateComplete;
      const panel = element.shadowRoot!.querySelector(
        'policy-simulator'
      ) as any;
      expect(panel.draftYaml).to.include('name: unsaved');
      expect(panel.shadowRoot).to.equal(null);
      expect((element as any)._yamlDraft).to.include('name: unsaved');
    });

    it('seeds the editor with the exported policy YAML', async () => {
      const { stub } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._activeTab = 'files';
      await element.updateComplete;

      expect((element as any)._yamlDraft).to.contain('metadata:');
      const editor = element.shadowRoot?.querySelector(
        '[data-testid="policy-yaml-editor"]'
      );
      expect(editor).to.exist;
      expect((editor as any).value).to.contain('name: live');
    });

    it('blocks the save when validation fails and never uploads', async () => {
      const { stub, calls } = createYamlStub({ valid: false });
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._activeTab = 'files';
      (element as any)._onYamlDraftInput('version: "1.0"\ntools: banish\n');
      const focusErrors = sinon.spy(element as any, '_focusYamlErrors');
      await (element as any)._saveYamlDraft();
      await element.updateComplete;

      expect(calls.validated).to.equal(1);
      expect(calls.previewed).to.equal(0);
      expect(calls.uploaded).to.be.false;
      expect((element as any)._yamlErrors).to.have.length(1);
      expect((element as any)._yamlErrors[0].message).to.contain('banish');
      expect(element.shadowRoot?.textContent).to.contain('was not applied');
      // The refusal sits above the editor, by Save, and takes focus.
      const errors = element.shadowRoot!.querySelector(
        '[data-testid="policy-yaml-errors"]'
      ) as HTMLElement;
      const editor = element.shadowRoot!.querySelector(
        '[data-testid="policy-yaml-editor"]'
      )!;
      expect(
        Boolean(
          errors.compareDocumentPosition(editor) &
          Node.DOCUMENT_POSITION_FOLLOWING
        ),
        'errors render before the editor'
      ).to.be.true;
      expect(errors.getAttribute('tabindex')).to.equal('-1');
      expect(focusErrors).to.have.been.calledOnce;
    });

    it('asks before leaving with an unsaved YAML draft', async () => {
      const { stub } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');
      (element as any)._activeTab = 'files';
      (element as any)._onYamlDraftInput('version: "1.0"\n');
      const prevent = sinon.stub().returns('prevented');
      const ask = sinon
        .stub(element as any, '_confirmDiscardYaml')
        .resolves(false);
      expect(await (element as any).onBeforeLeave({}, { prevent })).to.equal(
        'prevented'
      );
      expect(ask).to.have.been.calledOnce;
      expect(prevent).to.have.been.calledOnce;
    });

    it('validates then previews a valid draft instead of applying immediately', async () => {
      const { stub, calls } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._activeTab = 'files';
      (element as any)._onYamlDraftInput(
        'version: "1.0"\nmetadata:\n  name: x\n'
      );
      await (element as any)._saveYamlDraft();
      await element.updateComplete;

      expect(calls.validated).to.equal(1);
      expect(calls.previewed).to.equal(1);
      expect(calls.uploaded).to.be.false;
      expect((element as any)._yamlErrors).to.have.length(0);
      expect((element as any)._showDiffDialog).to.be.true;
      expect((element as any)._yamlDirty).to.be.true;

      await (element as any).applyPolicyFile();
      await element.updateComplete;

      expect(calls.uploaded).to.be.true;
      expect((element as any)._showDiffDialog).to.be.false;
      expect((element as any)._yamlDirty).to.be.false;
      expect((element as any)._yamlNotice).to.contain('saved and applied');
    });

    it('refuses to save an empty draft without calling the API', async () => {
      const { stub, calls } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._onYamlDraftInput('   ');
      await (element as any)._saveYamlDraft();

      expect(calls.validated).to.equal(0);
      expect(calls.previewed).to.equal(0);
      expect(calls.uploaded).to.be.false;
      expect((element as any)._yamlErrors[0].message).to.contain('empty');
    });

    it('does not upload when the save diff is cancelled', async () => {
      const { stub, calls } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._onYamlDraftInput(
        'version: "1.0"\nmetadata:\n  name: x\n'
      );
      await (element as any)._saveYamlDraft();
      await element.updateComplete;

      expect((element as any)._showDiffDialog).to.be.true;
      (element as any)._cancelDiffPreview();
      await element.updateComplete;

      expect(calls.previewed).to.equal(1);
      expect(calls.uploaded).to.be.false;
      expect((element as any)._showDiffDialog).to.be.false;
      expect((element as any)._yamlDirty).to.be.true;
    });

    it('clears the yaml-save flag when the diff dialog is dismissed', async () => {
      const { stub, calls } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any)._onYamlDraftInput(
        'version: "1.0"\nmetadata:\n  name: x\n'
      );
      await (element as any)._saveYamlDraft();
      await element.updateComplete;

      expect((element as any)._pendingYamlSave).to.equal(true);
      expect((element as any)._showDiffDialog).to.be.true;

      const dialog = element.shadowRoot?.querySelector(
        'sl-dialog[label="Preview policy changes"]'
      ) as HTMLElement;
      dialog.dispatchEvent(
        new CustomEvent('sl-request-close', {
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;

      expect((element as any)._pendingYamlSave).to.equal(false);
      expect((element as any)._showDiffDialog).to.be.false;
      expect(calls.uploaded).to.be.false;
    });

    it('opens Describe a change with a freshly refetched export', async () => {
      const { stub } = createYamlStub();
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      const before = stub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/policies/export')).length;

      await (element as any)._openGenerateDialog();
      await element.updateComplete;

      const after = stub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/policies/export')).length;
      expect(after).to.be.greaterThan(before);
      expect((element as any)._showGenerateDialog).to.be.true;

      const dialog = element.shadowRoot?.querySelector(
        'policy-generate-dialog'
      ) as any;
      expect(dialog.currentYaml).to.contain('name: live');
    });

    it('surfaces an error instead of opening the dialog when the export fails', async () => {
      const { stub } = createYamlStub({ exportOk: false });
      fetchStub = stub;
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      await (element as any)._openGenerateDialog();
      await element.updateComplete;

      expect((element as any)._showGenerateDialog).to.be.false;
      expect((element as any)._error).to.contain('Could not load');
    });
  });

  describe('YAML tab when the export fails', () => {
    it('shows an inline error with Retry instead of an empty editor', async () => {
      let code = 500;
      fetchStub = createFetchStub({ exportStatus: () => code });
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');
      (element as any)._activeTab = 'files';
      await element.updateComplete;
      // Let the tab's own reads settle so Retry is a request of its own.
      await new Promise((resolve) => setTimeout(resolve, 50));
      await element.updateComplete;

      const root = element.shadowRoot!;
      const error = root.querySelector(
        '[data-testid="policy-yaml-load-error"]'
      );
      expect(error, 'load error').to.exist;
      expect(error!.textContent).to.contain(
        'Could not load the current policy as YAML.'
      );
      expect(error!.getAttribute('role')).to.equal('alert');
      expect(root.querySelector('[data-testid="policy-yaml-editor"]')).to.equal(
        null
      );
      // Saving an empty draft would replace the live policy with nothing.
      for (const id of ['policy-yaml-save', 'policy-yaml-validate']) {
        expect(
          root.querySelector(`[data-testid="${id}"]`)?.hasAttribute('disabled'),
          id
        ).to.be.true;
      }

      code = 200;
      (
        root.querySelector(
          '[data-testid="policy-yaml-load-retry"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => root.querySelector('[data-testid="policy-yaml-editor"]'),
        'editor after retry'
      );
      expect(
        root.querySelector('[data-testid="policy-yaml-load-error"]')
      ).to.equal(null);
      expect((element as any)._yamlDraft).to.contain('version: "1.0"');
      expect(
        root
          .querySelector('[data-testid="policy-yaml-save"]')
          ?.hasAttribute('disabled')
      ).to.be.false;
    });
  });

  describe('Add rule dialog', () => {
    async function mountWithDialog() {
      fetchStub = createFetchStub({ tools: [sampleTool] });
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');
      (element as any).openModelIODialog();
      (element as any)._chooseTarget('model.request');
      (element as any)._applyPreset('block-pii-prompts');
      await element.updateComplete;
      return element;
    }

    it('keeps selected preset text readable against its background in both themes', async () => {
      const style = document.createElement('style');
      style.textContent = shoelaceLight + shoelaceDark;
      document.head.append(style);
      try {
        const element = await mountWithDialog();
        const card = element.shadowRoot!.querySelector(
          '[data-preset=block-pii-prompts]'
        )!;
        expect(card.getAttribute('aria-pressed')).to.equal('true');
        const luminance = (rgb: string) => {
          const [r, g, b] = rgb
            .match(/[\d.]+/g)!
            .map((n) => Number(n) / 255)
            .map((v) =>
              v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
            );
          return r * 0.2126 + g * 0.7152 + b * 0.0722;
        };
        for (const theme of ['light', 'dark']) {
          element.className = 'sl-theme-' + theme;
          const bg = luminance(getComputedStyle(card).backgroundColor);
          const text = getComputedStyle(card.querySelector('.preset-summary')!);
          const fg = luminance(text.color);
          expect(parseFloat(text.fontSize)).to.be.at.least(15);
          expect(
            (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05),
            theme
          ).to.be.at.least(4.5);
        }
      } finally {
        style.remove();
      }
    });

    it('prefills the exact server and tool, retaining the current filter when dismissed', async () => {
      const original = location.href;
      history.replaceState(null, '', '?server=s-1&tool=search_issues');
      try {
        fetchStub = createFetchStub({
          tools: ['s-1', 's-2'].map((source_id) => ({
            ...sampleTool,
            source: 'mcp',
            source_id,
            source_name: source_id,
          })),
        });
        const el = await fixture<PoliciesView>(
          html`<policies-view></policies-view>`
        );
        const view = el as any;
        await waitUntil(() => view._showModelIODialog);
        expect(view._selectedTool.source_id).to.equal('s-1');
        expect(view._scope).to.equal('');
        view._ruleQuery = 'read';
        view._ruleDecision = 'allow';
        view.closeModelIODialog();
        expect(view._ruleQuery).to.equal('read');
        expect(view._ruleDecision).to.equal('allow');
        expect(location.search).to.equal('?server=s-1');
      } finally {
        history.replaceState(null, '', original);
      }
    });

    it('opens the full page after choosing a tool for a new policy', async () => {
      const element = await mountWithDialog();
      (element as any)._chooseTarget('tool');
      await element.updateComplete;
      const picker = element.shadowRoot!.querySelector<HTMLInputElement>(
        '[aria-label="Policy tool"]'
      )!;
      const go = sinon.stub(Router, 'go');
      try {
        picker.value = 'search_issues';
        picker.dispatchEvent(new CustomEvent('sl-change'));
        expect(String(go.firstCall.args[0])).to.include(
          '/console/tools/builtin/search_issues/rules/new?'
        );
      } finally {
        go.restore();
      }
    });

    it('encodes tool option values so names with spaces stay intact', async () => {
      const element = await mountWithDialog();
      (element as any)._patchModelIOForm({ ruleType: 'tool' });
      await element.updateComplete;
      const option = element.shadowRoot?.querySelector(
        '[data-testid="rule-dialog"] sl-option'
      );
      expect(option?.getAttribute('value')).to.equal(
        encodeURIComponent('search_issues')
      );
    });

    it('shows Manage workflows when the action is require_approval', async () => {
      const element = await mountWithDialog();
      (element as any)._patchModelIOForm({ action: 'require_approval' });
      await element.updateComplete;

      expect(element.shadowRoot?.textContent).to.contain('Manage workflows');
    });

    it('stays open when an inner select hides', async () => {
      const element = await mountWithDialog();

      const dialog = element.shadowRoot?.querySelector(
        '[data-testid="rule-dialog"]'
      ) as HTMLElement;
      expect(dialog).to.exist;
      expect((element as any)._showModelIODialog).to.be.true;

      // Regression: the dialog used to listen for sl-hide, which every inner
      // sl-select emits when its dropdown closes.
      const select = element.shadowRoot?.querySelector('sl-select');
      expect(select).to.exist;
      select?.dispatchEvent(
        new CustomEvent('sl-hide', { bubbles: true, composed: true })
      );
      await element.updateComplete;

      expect((element as any)._showModelIODialog).to.be.true;
    });

    it('ignores an overlay dismissal but honours Cancel', async () => {
      const element = await mountWithDialog();

      const overlayClose = new CustomEvent('sl-request-close', {
        detail: { source: 'overlay' },
        cancelable: true,
      });
      (element as any)._handleModelIORequestClose(overlayClose);
      expect(overlayClose.defaultPrevented).to.be.true;
      expect((element as any)._showModelIODialog).to.be.true;

      (element as any)._handleModelIORequestClose(
        new CustomEvent('sl-request-close', {
          detail: { source: 'close-button' },
          cancelable: true,
        })
      );
      expect((element as any)._showModelIODialog).to.be.false;
    });

    it('clears incompatible fields on a target change and never broadens an empty match', async () => {
      const element = await mountWithDialog();
      const view = element as any;
      view._patchModelIOForm({
        detectClassifier: true,
        classifierName: 'sensitive',
        redactUpstream: true,
        approvalWorkflow: 'Review',
      });
      const root = element.shadowRoot!;
      const choose = async (selector: string, value: string) => {
        const field = root.querySelector<any>(selector)!;
        field.value = value;
        field.dispatchEvent(new CustomEvent('sl-change'));
        await element.updateComplete;
      };
      await choose('[data-testid=rule-type]', 'tool');
      expect(view._modelIOForm.approvalWorkflow).to.equal('');
      expect(view._modelIOForm.redactUpstream).to.equal(false);
      expect(view._modelIOForm.detectClassifier).to.equal(false);
      expect(root.textContent).to.contain('Target changed');
      const save = () =>
        root.querySelector<any>(
          '.rule-dialog sl-button[variant=primary][slot=footer]'
        )!;
      expect(save().disabled).to.be.true;
      expect(root.querySelector('.rule-review')?.textContent).to.include(
        'Choose a tool'
      );
      view._patchModelIOForm({ toolName: 'search_issues' });
      await element.updateComplete;
      expect(save().disabled).to.be.true;
      await choose('[data-testid=rule-scope]', 'matching');
      view._updateComparison({ field: 'title', value: 'a"b' });
      await element.updateComplete;
      expect(view._modelIOForm.toolExpression).to.equal(
        'args["title"] == ' + JSON.stringify('a"b')
      );
      expect(save().disabled).to.be.false;
      view._updateComparison({ value: '' });
      await element.updateComplete;
      expect(save().disabled).to.be.true;
      await view.saveModelIORule();
      expect(view._ruleDialogError).to.include('needs a condition');
      await choose('[data-testid=rule-scope]', 'every');
      expect(save().disabled).to.be.false;
      expect(root.querySelector('.rule-review')?.textContent).to.include(
        'Deny every call to search_issues on Built-in'
      );
      await choose('[aria-label="Policy action"]', 'allow');
      expect(root.querySelector('.rule-review')?.textContent).to.include(
        'Allow every call'
      );
      await choose('[aria-label="Policy action"]', 'require_approval');
      expect(save().disabled).to.be.true;
      await choose('[data-testid=rule-type]', 'model.response');
      expect(view._modelIOForm.toolName).to.equal('');
      expect(view._scope).to.equal('');
      expect(root.querySelector('[data-preset=block-pii-prompts]')).to.equal(
        null
      );
    });

    it('protects stored IDs, invalid expressions and the upstream redaction choice', async () => {
      const element = await mountWithDialog();
      const v = element as any;
      v._modelIORules = [
        { ...v.buildModelIORuleFromForm(), id: 'block-pii-prompts' },
      ];
      expect(v._ruleProblem()).to.include('already exists');
      v._applyPreset('block-pii-prompts');
      expect(v._modelIOForm.id).to.equal('block-pii-prompts-2');
      v._patchModelIOForm({ action: 'redact', expression: 'pii.found ==' });
      expect(v._ruleProblem()).to.include('operator');
      v._patchModelIOForm({ expression: 'pii.found == true' });
      expect(v._reviewRule()).to.include('stored copies only');
      v._patchModelIOForm({ redactUpstream: true });
      expect(v._reviewRule()).to.include('Rewrite');
      expect(v.buildModelIORuleFromForm().redact_upstream).to.equal(true);
      v._chooseTarget('model.response');
      v._chooseScope('every');
      expect(v.buildModelIORuleFromForm().redact_upstream).to.equal(false);
      expect(v.buildModelIORuleFromForm().conditions[0].expression).to.equal(
        'true'
      );
    });

    it('explains what each detector produces', async () => {
      const element = await mountWithDialog();

      const text = element.shadowRoot?.textContent ?? '';
      expect(text).to.contain('Detectors scan the text and produce facts');
      expect(text).to.contain('pii.types_found');
      expect(text).to.contain('injection.matched_patterns');
      expect(text).to.contain('moderation.categories');
    });

    it('warns when the condition reads a detector that is switched off', async () => {
      const element = await mountWithDialog();

      (element as any)._patchModelIOForm({
        conditionMode: 'custom',
        expression: 'injection.score > 0.7',
        detectInjection: false,
      });
      await element.updateComplete;

      const warnings = element.shadowRoot?.querySelector(
        '[data-testid="rule-warnings"]'
      );
      expect(warnings?.textContent).to.contain('injection.*');
    });

    it('maps a preset to its detector, condition, and action', async () => {
      const element = await mountWithDialog();

      (element as any)._applyPreset('flag-injection');
      await element.updateComplete;

      const rule = (element as any).buildModelIORuleFromForm();
      expect(rule.id).to.equal('flag-injection');
      expect(rule.target).to.equal('model.request');
      expect(rule.detectors.injection).to.equal(true);
      expect(rule.detectors.pii).to.be.undefined;
      expect(rule.conditions[0].expression).to.equal('injection.score > 0.7');
      expect(rule.conditions[0].action).to.equal('require_approval');

      (element as any)._applyPreset('block-flagged-completions');
      await element.updateComplete;
      const responseRule = (element as any).buildModelIORuleFromForm();
      expect(responseRule.target).to.equal('model.response');
      expect(responseRule.detectors.moderation).to.equal(true);
      expect(responseRule.conditions[0].expression).to.equal(
        'moderation.flagged == true'
      );
      expect(responseRule.conditions[0].action).to.equal('deny');
    });

    it('re-applies the selected preset when switching back from a custom expression', async () => {
      const element = await mountWithDialog();

      (element as any)._applyPreset('flag-injection');
      await element.updateComplete;
      (element as any)._patchModelIOForm({
        conditionMode: 'custom',
        expression: 'injection.score > 0.99',
        detectPii: true,
        detectInjection: false,
      });
      await element.updateComplete;

      expect((element as any)._modelIOForm.presetId).to.equal('flag-injection');
      expect((element as any)._modelIOForm.expression).to.equal(
        'injection.score > 0.99'
      );

      (element as any)._setConditionMode('preset');
      await element.updateComplete;

      const form = (element as any)._modelIOForm;
      expect(form.conditionMode).to.equal('preset');
      expect(form.presetId).to.equal('flag-injection');
      expect(form.expression).to.equal('injection.score > 0.7');
      expect(form.action).to.equal('require_approval');
      expect(form.target).to.equal('model.request');
      expect(form.detectInjection).to.be.true;
      expect(form.detectPii).to.be.false;
      expect(form.detectModeration).to.be.false;
    });

    it('sends condition_type for a model rule with a CEL expression', async () => {
      const element = await mountWithDialog();

      (element as any)._patchModelIOForm({
        id: 'deny-cel',
        conditionMode: 'custom',
        action: 'deny',
        expression: "'credit_card' in pii.types_found",
      });
      await element.updateComplete;
      const rule = (element as any).buildModelIORuleFromForm();
      expect(rule.conditions[0].condition_type).to.equal('cel');

      (element as any)._patchModelIOForm({ expression: 'pii.found == true' });
      await element.updateComplete;
      expect(
        (element as any).buildModelIORuleFromForm().conditions[0].condition_type
      ).to.equal('simple');
    });

    it('posts the model rule condition_type on save', async () => {
      const element = await mountWithDialog();

      (element as any)._patchModelIOForm({
        id: 'deny-cel',
        conditionMode: 'custom',
        action: 'deny',
        expression: "'credit_card' in pii.types_found",
      });
      await element.updateComplete;
      await (element as any).saveModelIORule();

      const post = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).endsWith('/api/v1/policies/model-io-rules') &&
            (c.args[1] as RequestInit | undefined)?.method === 'POST'
        );
      expect(post, 'model rule POST').to.exist;
      const body = JSON.parse(
        String((post!.args[1] as RequestInit | undefined)?.body)
      );
      expect(body.conditions[0].condition_type).to.equal('cel');
    });

    it('keeps PII types, descriptions, timeout and extra conditions when editing', async () => {
      const stored = {
        id: 'pii-strict',
        target: 'model.request',
        enabled: true,
        description: 'Narrow PII scan',
        detector_timeout_ms: 30000,
        detectors: { pii: { types: ['email'] } },
        conditions: [
          {
            expression: 'pii.found == true',
            action: 'deny',
            condition_type: 'simple',
            description: 'Any PII at all',
          },
          {
            expression: 'pii.types_found.contains("ssn")',
            action: 'require_approval',
          },
        ],
      };
      fetchStub = createFetchStub({
        tools: [sampleTool],
        modelIORules: [stored],
      });
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any).openModelIODialog(stored);
      await element.updateComplete;
      await (element as any).saveModelIORule();

      const put = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes(
              '/api/v1/policies/model-io-rules/pii-strict'
            ) && (c.args[1] as RequestInit | undefined)?.method === 'PUT'
        );
      expect(put, 'model rule PUT').to.exist;
      const body = JSON.parse(
        String((put!.args[1] as RequestInit | undefined)?.body)
      );
      expect(body.detectors.pii.types).to.deep.equal(['email']);
      expect(body.description).to.equal('Narrow PII scan');
      expect(body.detector_timeout_ms).to.equal(30000);
      expect(body.conditions).to.have.length(2);
      expect(body.conditions[0].condition_type).to.equal('simple');
      expect(body.conditions[0].description).to.equal('Any PII at all');
      expect(body.conditions[1].expression).to.equal(
        'pii.types_found.contains("ssn")'
      );
      expect(body.conditions[1].condition_type).to.equal('cel');
    });

    it('heals a legacy simple rule whose expression needs CEL on save', async () => {
      // Before the backend guard existed, a CEL expression could be stored
      // with condition_type 'simple'. Opening and saving the rule untouched
      // must not 422: the selector defaults to auto and the save sends cel.
      const stored = {
        id: 'legacy-cel',
        target: 'model.request',
        enabled: true,
        detectors: { pii: { types: ['email'] } },
        conditions: [
          {
            expression: "'credit_card' in pii.types_found",
            action: 'deny',
            condition_type: 'simple',
          },
        ],
      };
      fetchStub = createFetchStub({
        tools: [sampleTool],
        modelIORules: [stored],
      });
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any).openModelIODialog(stored);
      await element.updateComplete;

      expect((element as any)._modelIOForm.conditionType).to.equal('auto');
      await (element as any).saveModelIORule();

      const put = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes(
              '/api/v1/policies/model-io-rules/legacy-cel'
            ) && (c.args[1] as RequestInit | undefined)?.method === 'PUT'
        );
      expect(put, 'model rule PUT').to.exist;
      const body = JSON.parse(
        String((put!.args[1] as RequestInit | undefined)?.body)
      );
      expect(body.conditions[0].condition_type).to.equal('cel');
      expect(body.detectors.pii.types).to.deep.equal(['email']);
    });

    it('heals a legacy simple extra condition whose expression needs CEL', async () => {
      // The form edits only the first condition, so a CEL-shaped second
      // condition stored as `simple` has no selector to correct it. Saving
      // the untouched rule must still send `cel` for it, or the backend
      // rejects the whole-rule PUT with 422.
      const stored = {
        id: 'legacy-multi',
        target: 'model.request',
        enabled: true,
        detectors: { pii: true },
        conditions: [
          {
            expression: 'pii.found == true',
            action: 'deny',
            condition_type: 'simple',
          },
          {
            expression: "'ssn' in pii.types_found",
            action: 'require_approval',
            condition_type: 'simple',
          },
        ],
      };
      fetchStub = createFetchStub({
        tools: [sampleTool],
        modelIORules: [stored],
      });
      const element = (await fixture(
        html`<policies-view></policies-view>`
      )) as PoliciesView;
      await waitUntil(() => !(element as any)._loading, 'still loading');

      (element as any).openModelIODialog(stored);
      await element.updateComplete;
      await (element as any).saveModelIORule();

      const put = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]).includes(
              '/api/v1/policies/model-io-rules/legacy-multi'
            ) && (c.args[1] as RequestInit | undefined)?.method === 'PUT'
        );
      expect(put, 'model rule PUT').to.exist;
      const body = JSON.parse(
        String((put!.args[1] as RequestInit | undefined)?.body)
      );
      expect(body.conditions[1].condition_type).to.equal('cel');
    });

    it('lets the author force CEL when automatic detection would pick simple', async () => {
      const element = await mountWithDialog();

      // The backend simple parser rejects parentheses, while the frontend
      // heuristic would call this simple; the override must send CEL.
      (element as any)._patchModelIOForm({
        id: 'deny-paren',
        conditionMode: 'custom',
        action: 'deny',
        expression: '(pii.found == true)',
        conditionType: 'cel',
      });
      await element.updateComplete;

      const select = element.shadowRoot?.querySelector(
        '[data-testid="condition-type"]'
      );
      expect(select, 'condition language override').to.exist;
      expect(
        (element as any).buildModelIORuleFromForm().conditions[0].condition_type
      ).to.equal('cel');
    });

    it('refuses to save a deny rule with no condition', async () => {
      const element = await mountWithDialog();

      (element as any)._patchModelIOForm({
        id: 'deny-everything',
        action: 'deny',
        expression: '   ',
      });
      await (element as any).saveModelIORule();

      expect((element as any)._ruleDialogError).to.contain('needs a condition');
      expect((element as any)._showModelIODialog).to.be.true;
      const posted = fetchStub
        .getCalls()
        .filter(
          (c) =>
            String(c.args[0]).endsWith('/api/v1/policies/model-io-rules') &&
            (c.args[1] as RequestInit | undefined)?.method === 'POST'
        );
      expect(posted).to.have.length(0);
    });
  });

  it('View diff opens the preview without a roll back button', async () => {
    fetchStub = createFetchStub();
    const element = (await fixture(
      html`<policies-view></policies-view>`
    )) as PoliciesView;
    await waitUntil(() => !(element as any)._loading, 'still loading');
    (element as any)._activeTab = 'files';
    await (element as any).loadVersions();
    await element.updateComplete;

    const version = {
      id: 'ver-2',
      version_number: 2,
      tag: null,
      description: 'Older',
      created_at: '2026-05-01T10:00:00Z',
      created_by_user_id: '9f1d0f2e-0000-4000-8000-000000000009',
      is_active: false,
      snapshot_summary: {
        mcp_servers_count: 0,
        tools_count: 1,
        policies_count: 0,
      },
    };
    await (element as any).openRollbackPreview(version, false);
    await waitUntil(
      () => (element as any)._showRollbackDialog === true,
      'diff dialog did not open'
    );
    await element.updateComplete;

    const dialog = element.shadowRoot?.querySelector(
      'sl-dialog[label="Version diff"]'
    );
    expect(dialog).to.exist;
    expect(dialog?.textContent).to.not.contain('Roll back');
    expect((element as any)._rollbackConfirmVisible).to.be.false;
  });
  it('protects=approve-once shares YAML and workflow picker; fails_when=toggle has no policy effect; no_claim=no apply API', async () => {
    fetchStub = createFetchStub({ workflows: [sampleWorkflow] });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    const view = element as any;
    view._yamlDraft = 'version: "1.0"\ndefaults:\n  unknown_tools: allow\n';
    view._activeTab = 'files';
    view._setDefaults('require_approval_for_new_tools', true);
    view._setDefaults('default_approval_workflow', sampleWorkflow.name);
    await element.updateComplete;
    expect(view._yamlDraft).to.include('require_approval_for_new_tools: true');
    expect(view._yamlDraft).to.include(
      'default_approval_workflow: Standard Approval'
    );
    view._activeTab = 'rules';
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector(
        'sl-select[label="Default approval workflow"]'
      )
    ).to.exist;
  });

  it('links Tools seen to the only defaults form on Rules and keeps the YAML draft', async () => {
    fetchStub = createFetchStub({ workflows: [sampleWorkflow] });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    const view = element as any;
    const root = element.shadowRoot!;
    const toggle = root.querySelector<any>(
      'sl-tab-panel[name="rules"] [data-testid="approve-once"]'
    );
    expect(toggle).to.exist;
    expect(
      root.querySelectorAll('[data-testid="approve-once"]')
    ).to.have.length(1);
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await element.updateComplete;
    expect(view._yamlDraft).to.contain('require_approval_for_new_tools: true');
    expect(view._yamlDirty).to.equal(true);
    const draft = view._yamlDraft;
    root.querySelector<any>('sl-tab-group').show('tools-seen');
    await waitUntil(
      () => !!root.querySelector('[data-testid="tools-seen-defaults"]')
    );
    root
      .querySelector<HTMLElement>('[data-testid="tools-seen-defaults"]')!
      .click();
    await waitUntil(() => view._activeTab === 'rules');
    expect(view._yamlDraft).to.equal(draft);
    expect(
      root.querySelector<any>('[data-testid="approve-once"]').checked
    ).to.equal(true);
    root.querySelector<HTMLElement>('[data-testid="review-defaults"]')!.click();
    await waitUntil(() => view._activeTab === 'files');
    expect(view._yamlDraft).to.equal(draft);
    expect(root.querySelector('[data-testid="policy-yaml-save"]')).to.exist;
  });

  it('describes unmatched calls honestly when defaults deny or require approval', async () => {
    fetchStub = createFetchStub();
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    for (const action of ['deny', 'require_approval']) {
      (element as any)._setDefaults('unknown_tools', action);
      await element.updateComplete;
      expect(
        element
          .shadowRoot!.querySelector('view-header')!
          .getAttribute('description')
      ).to.contain('follow the policy defaults');
      expect(element.shadowRoot!.textContent).not.to.contain(
        'Traffic is allowed when no rule matches'
      );
    }
  });

  const seenEntry = () => ({
    id: 'entry-1',
    tool_source: 'mcp',
    server_label: 'docs',
    mcp_server_id: null,
    tool_name: 'fetch',
    state: 'pending',
    first_seen_at: '2026-11-01T10:00:00Z',
    first_seen_agent_id: null,
  });

  it('names servers and observers while keeping their IDs in disclosures', async () => {
    fetchStub = createFetchStub({
      registry: [
        {
          ...seenEntry(),
          mcp_server_id: 'server-1',
          server_name: 'Documentation',
          first_seen_agent_id: 'agent-1',
          first_seen_agent_name: 'Example agent',
        },
      ],
    });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    (element as any)._activeTab = 'tools-seen';
    await (element as any)._loadRegistry();
    await element.updateComplete;
    const table = element.shadowRoot!.querySelector(
      'table[aria-label="Tools seen"]'
    )!;
    expect(table.textContent).to.include('Documentation');
    expect(table.textContent).to.include('Example agent');
    expect(table.querySelectorAll('details')).to.have.length(2);
    expect(table.querySelector('details code')!.textContent).to.equal(
      'server-1'
    );
  });

  it('protects=tools seen list and state filter; fails_when=wrong route or stale rows; no_claim=HTTP mocked', async () => {
    fetchStub = createFetchStub({ registry: [seenEntry()] });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    const view = element as any;
    view._activeTab = 'tools-seen';
    await view._loadRegistry();
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('table[aria-label="Tools seen"]')
        ?.textContent
    ).to.include('fetch');
    view._registryFilter = 'denied';
    await view._loadRegistry();
    expect(view._registryEntries).to.have.length(0);
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('state=denied'))
    ).to.equal(true);
  });

  it('protects=approve and revoke post explicit outcomes; fails_when=UI sends wrong decision; no_claim=HTTP mocked', async () => {
    fetchStub = createFetchStub({ registry: [seenEntry()] });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    const view = element as any;
    await view._loadRegistry();
    await view._decideRegistry('entry-1', 'approved');
    expect(view._registryEntries[0].state).to.equal('approved');
    const cancelled = view._decideRegistry('entry-1', 'denied');
    const copy = await answerConfirmDialog(false);
    await cancelled;
    expect(copy).to.include('docs / fetch');
    expect(copy).to.include('Deny and revoke');
    expect(view._registryEntries[0].state).to.equal('approved');
    const revoked = view._decideRegistry('entry-1', 'denied');
    await answerConfirmDialog(true);
    await revoked;
    expect(view._registryEntries[0].state).to.equal('denied');
    const posts = fetchStub
      .getCalls()
      .filter((call) => (call.args[1] as RequestInit)?.method === 'POST');
    expect(
      posts.map(
        (call) => JSON.parse(String((call.args[1] as RequestInit).body)).state
      )
    ).to.deep.equal(['approved', 'denied']);
  });

  it('protects=failed decisions remain visible and read-only hides actions; fails_when=failed approval appears granted; no_claim=HTTP and permissions mocked', async () => {
    fetchStub = createFetchStub({ registryFailure: true });
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !(element as any)._loading);
    const view = element as any;
    view._activeTab = 'tools-seen';
    view._canManagePolicies = false;
    view._registryEntries = [seenEntry()];
    await view._decideRegistry('entry-1', 'approved');
    await element.updateComplete;
    expect(view._registryEntries[0].state).to.equal('pending');
    expect(view._registryError).to.include('Could not save');
    expect(
      element.shadowRoot?.querySelector('sl-button[aria-label="Approve fetch"]')
    ).to.equal(null);
  });
});

describe('MCP policy defaults', () => {
  it('protects=defaults share YAML; fails_when=unrelated policy is erased; no_claim=no API apply', async () => {
    const element = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    const view = element as any;
    view._yamlDraft =
      'version: "1.0"\nmetadata:\n  name: Example\n# Keep this comment\ndefaults:\n  inherit_from_parent: false\n';
    view._setDefaults('unknown_tools', 'deny');
    expect(view._yamlDraft).to.include('unknown_tools: deny');
    expect(view._yamlDraft).to.include('inherit_from_parent: false');
    expect(view._yamlDraft).to.include('# Keep this comment');
    expect(view._yamlDraft).to.include('name: Example');
    expect(view._yamlDirty).to.equal(true);
  });
});
