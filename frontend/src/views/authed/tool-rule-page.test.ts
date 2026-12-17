import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { Router, type RouterLocation } from '../../router';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './tool-rule-page';
import type { ToolRulePage } from './tool-rule-page';

const tool = {
  name: 'issue_refund',
  source: 'mcp',
  source_id: 'payments',
  source_name: 'Payments',
  schema: {
    properties: {
      amount: { type: 'integer', description: 'Amount in USD cents' },
    },
  },
  is_enabled: true,
  approval_workflow_id: null,
  config_id: 'configured',
  access_rules: [
    {
      id: 'review',
      action: 'require_approval',
      priority: 0,
      is_enabled: true,
      condition_expression: 'args.amount > 5000',
    },
  ],
};
function enter(element: ToolRulePage, query: string): void {
  element.onAfterEnter({
    searchParams: new URLSearchParams(query),
  } as RouterLocation);
}
describe('Shared rule page', () => {
  let fetch: sinon.SinonStub;
  let approval: Record<string, unknown>;
  let overrides: Record<string, unknown>;
  let go: sinon.SinonStub;
  beforeEach(() => {
    invalidateApiCaches();
    overrides = {};
    go = sinon.stub(Router, 'go').returns(false);
    localStorage.setItem('accessToken', 'test');
    approval = {
      id: 'call',
      tool_name: tool.name,
      tool_configuration_id: tool.config_id,
      rule_context: { source: 'tool_access_rule', rule_id: 'review' },
      tool_args: {
        amount: 0,
        label: 'a"b',
        memo: 'x'.repeat(3000),
        invoice: { region: 'east' },
        _preloop_tool_origin: 'native',
        _permission_prompt_fingerprint: 'removed',
      },
    };
    fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const path = new URL(String(input), location.origin).pathname.replace(
          '/api/v1/',
          ''
        );
        const data: Record<string, unknown> = {
          'auth/users/me': {
            id: 'viewer',
            account_id: 'account',
            permissions: [
              'manage_tools',
              'view_tools',
              'manage_policies',
              'view_policies',
            ],
          },
          features: { features: { policy_simulation: true } },
          tools: [
            tool,
            {
              ...tool,
              name: 'other',
              source_id: 'other',
              config_id: 'second',
              schema: { properties: { other: { type: 'string' } } },
            },
          ],
          'mcp-servers': [{ id: 'payments' }, { id: 'other' }],
          'approval-workflows': [
            { id: 'finance', name: 'Finance', is_default: true },
          ],
          'account/governance-defaults': { defaults: {}, mcp_default: 'deny' },
          'approval-requests/call': approval,
          'policies/evaluate': {
            decision: 'allow',
            matched_rule: 'draft-1',
            checked_rules: [{ id: 'draft-1', matched: true }],
          },
        };
        const payload = overrides[path] ?? data[path] ?? [];
        return payload instanceof Response
          ? payload.clone()
          : new Response(JSON.stringify(payload));
      });
  });
  afterEach(() => {
    resetConsolePreferencesForTest();
    fetch.restore();
    go.restore();
    localStorage.clear();
    sessionStorage.clear();
    invalidateApiCaches();
  });
  for (const missing of ['feature', 'permission']) {
    it(
      'keeps the ladder without replay when missing the simulation ' + missing,
      async () => {
        if (missing === 'feature') overrides.features = { features: {} };
        else
          overrides['auth/users/me'] = {
            id: 'viewer',
            account_id: 'account',
            permissions: ['manage_tools', 'manage_policies'],
          };
        const page = await mount('from_approval=call&step=check');
        const root = page.shadowRoot!;
        expect(root.querySelector('tool-rule-ladder')).to.exist;
        expect(root.querySelector('policy-simulator, rule-call-preview')).to.be
          .null;
        expect(root.textContent).to.contain('Simulation is unavailable');
        expect(
          fetch
            .getCalls()
            .some((c) => String(c.args[0]).includes('policies/evaluate'))
        ).to.be.false;
      }
    );
  }
  it('shows the account intent setting only on approval decisions', async () => {
    const page = await mount(url + '&step=decision');
    page
      .shadowRoot!.querySelector<HTMLElement>('button.require_approval')!
      .click();
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('approval-intent-setting')).to.exist;
    page.shadowRoot!.querySelector<HTMLElement>('button.allow')!.click();
    await page.updateComplete;
    expect(page.shadowRoot!.querySelector('approval-intent-setting')).to.be
      .null;
  });
  it('carries inspected code and the ordered request outline into the call editor', async () => {
    approval.tool_args = { source: 'runOperation()' };
    approval.rule_context = {
      source: 'tool_access_rule',
      rule_id: 'review',
      code_inspection: {
        language: 'typescript',
        argument: 'source',
        complete: true,
        requests: [
          { method: 'POST', path: '/first' },
          { method: 'PUT', path: '/second' },
        ],
      },
    };
    const page = await mount('from_approval=call&step=when');
    const root = page.shadowRoot!;
    await waitUntil(() => !!root.querySelector('approval-code'));
    expect(
      root.querySelector('approval-code')!.shadowRoot!.textContent
    ).to.include('TypeScript');
    expect(root.textContent).to.match(/POST \/first[\s\S]*PUT \/second/);
  });
  it('pins an approval before its deciding rule and keeps JSON intact when dropping one argument', async () => {
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    const root = page.shadowRoot!;
    enter(page, 'from_approval=call');
    await waitUntil(
      () => root.querySelector('h2')?.textContent === 'What happens?'
    );
    const preview = root.querySelector('rule-call-preview') as HTMLElement & {
      beforeId: string;
      draft: { condition_expression: string };
    };
    expect(preview.beforeId).to.equal('review');
    expect(preview.draft.condition_expression)
      .to.include('args["amount"] == 0')
      .and.include('{"region":"east"}')
      .and.not.include('x'.repeat(3000))
      .and.not.include('_preloop')
      .and.not.include('fingerprint');
    enter(page, 'from_approval=call&step=when');
    await waitUntil(() => !!root.querySelector('.argument input'));
    root.querySelector<HTMLInputElement>('.argument input')!.click();
    await page.updateComplete;
    enter(page, 'from_approval=call&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    expect(root.querySelector('details pre')!.textContent).not.to.include(
      'amount'
    );
    expect(root.querySelector('details pre')!.textContent).to.include(
      JSON.stringify('a"b')
    );
  });
  it('refuses to resolve a native approval to a same-name server tool', async () => {
    approval.rule_context = { source: 'agent_permission_hook' };
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'from_approval=call');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('unavailable')
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('restores the later decision and the edited condition on reload', async () => {
    const query = 'draft=one&source=payments&tool=issue_refund&rule=review';
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, query + '&step=decision');
    await waitUntil(() => !!page.shadowRoot!.querySelector('button.deny'));
    page.shadowRoot!.querySelector<HTMLButtonElement>('button.deny')!.click();
    page.remove();
    const restored = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(restored, query + '&step=when');
    await waitUntil(() => !!restored.shadowRoot!.querySelector('nav'));
    expect(restored.shadowRoot!.querySelector('nav')!.textContent).to.include(
      'Deny'
    );
    expect(
      restored.shadowRoot!.querySelector<HTMLInputElement>(
        '[aria-label="Value 1"]'
      )!.value
    ).to.equal('5000');
  });
  async function mount(query: string): Promise<ToolRulePage> {
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, query);
    await waitUntil(() => !!page.shadowRoot!.querySelector('fieldset'));
    return page;
  }
  const url = 'draft=one&source=payments&tool=issue_refund';
  for (const modern of [false, true]) {
    for (const allowed of [false, true]) {
      it(`gates workflow creation and management (new frame ${modern}, allowed ${allowed})`, async () => {
        setNewConsoleForTest(modern);
        overrides['auth/users/me'] = {
          id: 'member',
          permissions: [
            'manage_tools',
            'view_tools',
            'manage_policies',
            ...(allowed ? ['manage_approval_workflows'] : []),
          ],
        };
        const page = await mount(url + '&rule=review&step=decision');
        const root = page.shadowRoot!;
        expect(root.textContent).to.contain('Who decides?');
        expect(root.textContent!.includes('Create workflow')).to.equal(allowed);
        const link = root.querySelector('a[href*="workflows"]');
        if (!allowed) {
          expect(link).to.be.null;
          return;
        }
        expect(link?.getAttribute('href')).to.equal(
          modern
            ? '/console/rules/approval-workflows?tab=workflows&edit_workflow=finance'
            : '/console/tools?tab=workflows&edit_workflow=finance'
        );
      });
    }
  }
  function click(page: ToolRulePage, label: string): void {
    const button = [...page.shadowRoot!.querySelectorAll('button')].find(
      (el) => el.textContent!.trim() === label
    );
    expect(button, label).to.exist;
    button!.click();
  }
  function input(
    element: HTMLTextAreaElement | HTMLInputElement,
    value: string
  ): void {
    element.value = value;
    element.dispatchEvent(new Event('input'));
  }
  async function saved(path: string): Promise<Record<string, unknown>> {
    await waitUntil(() => go.called);
    const request = fetch
      .getCalls()
      .find(
        (call) => String(call.args[0]).endsWith(path) && call.args[1]?.body
      );
    return JSON.parse(request!.args[1].body);
  }
  it('proposes an edit without mutating the tool for a rule reader', async () => {
    overrides.features = { features: { rbac: true } };
    overrides['auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      permissions: [
        'view_tools',
        'view_policies',
        'view_mcp_servers',
        'view_approvals',
      ],
    };
    const page = await mount(url + '&rule=review&step=decision');
    click(page, 'Allow');
    enter(page, url + '&rule=review&step=check');
    await waitUntil(() => !!page.shadowRoot!.querySelector('.summary'));
    click(page, 'Propose change');
    const body = await saved('/policies/proposals');
    expect(body.operations).to.deep.include({
      op: 'replace',
      server: 'Payments',
      tool: 'issue_refund',
      index: 0,
      rule: {
        action: 'allow',
        expression: 'args.amount > 5000',
        enabled: true,
        condition_type: 'simple',
        description: null,
        approval_workflow: null,
      },
    });
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/access-rules/'))
    ).to.be.false;
  });
  it('keeps long arguments opt-in, supports a partial string and preserves nested object equality', async () => {
    const code = 'x'.repeat(4999) + '\n';
    const options = Object.fromEntries(
      Array.from({ length: 40 }, (_, i) => [
        'key_' + i,
        { nested: { value: i } },
      ])
    );
    approval.tool_args = { code, options, count: 0 };
    const page = await mount('from_approval=call&step=when');
    const root = page.shadowRoot!;
    const [codeRow, objectRow] = root.querySelectorAll('.argument');
    expect(
      codeRow.querySelector('summary')!.textContent!.length
    ).to.be.lessThan(150);
    expect(codeRow.querySelector('pre')!.textContent).to.equal(code);
    expect(objectRow.querySelector('input')!.checked).to.be.false;
    codeRow.querySelector('input')!.click();
    await page.updateComplete;
    const select = codeRow.querySelector('select')!;
    select.value = 'contains';
    select.dispatchEvent(new Event('change'));
    await page.updateComplete;
    input(codeRow.querySelector('textarea')!, 'a"b');
    await page.updateComplete;
    objectRow.querySelector('input')!.click();
    enter(page, 'from_approval=call&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    click(page, 'Save rule');
    const rule = await saved('/configured/access-rules');
    expect(rule.before_approval_rule_id).to.equal('review');
    expect(rule.condition_expression).to.equal(
      'args["count"] == 0 && args["code"].contains("a\\"b") && args["options"] == ' +
        JSON.stringify(options)
    );
    expect(rule.condition_type).to.equal('cel');
  });
  it('carries a generated allow warning into the rule preview', async () => {
    const target = { tool: tool.name, server: tool.source_name };
    overrides['policies/generate'] = {
      yaml: 'tools: []',
      warnings: [],
      tool_matches: [
        { ...target, action: 'allow', write_warning: 'Write verb “refund”' },
      ],
      changes: [
        {
          ...target,
          rules: [{ new: true, expression: 'true', action: 'allow' }],
        },
      ],
    };
    const page = await mount(url);
    click(page, 'Describe in words');
    await page.updateComplete;
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Allow all refunds');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => root.querySelector('details pre'));
    enter(page, url + '&step=decision');
    await waitUntil(() => root.querySelector('[data-testid=tool-matches]'));
    expect(
      root.querySelector('[data-testid=tool-matches] [role=alert]')!.textContent
    ).to.contain('refund');
  });

  it('uses the scoped authoring API, shows the returned checks and YAML, and invalidates a changed prompt', async () => {
    overrides['policies/generate'] = {
      yaml: 'version: "1.0"\ntools: []',
      warnings: ['Review the currency.'],
      changes: [
        {
          tool: tool.name,
          server: tool.source_name,
          rules: [
            { new: true, expression: 'args.amount > 4100', action: 'deny' },
          ],
        },
      ],
      checks: [{ label: '4101 cents', outcome_text: 'Denied', ok: true }],
    };
    const page = await mount(url);
    expect(
      fetch
        .getCalls()
        .some((c) => String(c.args[0]).includes('/policies/export'))
    ).to.be.false;
    click(page, 'Describe in words');
    await page.updateComplete;
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Deny refunds over 41 dollars');
    await page.updateComplete;
    click(page, 'Draft and check');
    await waitUntil(() => root.textContent!.includes('Checked against'));
    expect(root.textContent).to.contain('4101 cents · Denied');
    expect(root.textContent).to.contain('Review the currency.');
    expect(root.querySelector('details pre')!.textContent).to.contain(
      'tools: []'
    );
    expect(
      JSON.parse(
        fetch
          .getCalls()
          .find((c) => String(c.args[0]).endsWith('/policies/generate'))!
          .args[1].body
      )
    ).to.include({
      scope_mcp_server_name: 'Payments',
      scope_tool_name: tool.name,
    });
    input(root.querySelector('textarea')!, 'Change threshold');
    await page.updateComplete;
    expect(root.textContent).not.to.contain('Checked against');
    click(page, 'Continue');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'Draft and check'
    );
  });
  it('keeps the existing evaluator and spelling when editing only the decision', async () => {
    for (const expression of [
      '  record_id == "example.contains(value)"  ',
      ' TRUE ',
      'args.amount>5000',
    ]) {
      overrides.tools = [
        {
          ...tool,
          access_rules: [
            {
              ...tool.access_rules[0],
              condition_expression: expression,
              condition_type: 'simple',
            },
          ],
        },
      ];
      const page = await mount(url + '&rule=review&step=decision');
      click(page, 'Allow');
      enter(page, url + '&rule=review&step=check');
      await waitUntil(() => !!page.shadowRoot!.querySelector('.summary'));
      click(page, 'Save rule');
      expect(await saved('/access-rules/review')).to.include({
        action: 'allow',
        condition_expression: expression,
        condition_type: 'simple',
      });
      fetch.resetHistory();
      go.resetHistory();
      page.remove();
    }
  });
  it('links the conflicting rule and keeps unsaved changes until a successful retry', async () => {
    const path = 'tool-configurations/configured/access-rules';
    overrides[path] = new Response(
      JSON.stringify({
        detail: {
          code: 'duplicate_access_rule',
          rule_id: 'first',
          message: 'Rule exists',
        },
      }),
      { status: 409 }
    );
    const page = await mount(url + '&step=check');
    const root = page.shadowRoot!;
    input(root.querySelector('textarea')!, 'Reason');
    const unload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).to.be.true;
    click(page, 'Save rule');
    await waitUntil(() => !!root.querySelector('[role=alert] a'));
    expect(root.querySelector('[role=alert] a')!.getAttribute('href')).to.equal(
      '/console/policies?rule=first'
    );
    expect(root.querySelector('textarea')!.value).to.equal('Reason');
    expect(go.called).to.be.false;
    overrides[path] = {};
    click(page, 'Save rule');
    await waitUntil(() => go.called);
    expect(
      window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
    ).to.be.true;
  });
  it('saves native tools with the agent source and reuses the configuration on retry', async () => {
    overrides.tools = [
      {
        ...tool,
        source: 'agent',
        source_id: null,
        config_id: null,
        name: 'write_file',
      },
    ];
    overrides['tool-configurations'] = { id: 'native' };
    const path = 'tool-configurations/native/access-rules';
    overrides[path] = new Response(
      JSON.stringify({ detail: 'Invalid condition' }),
      { status: 422 }
    );
    const page = await mount('source=agent&tool=write_file&step=check');
    click(page, 'Save rule');
    await waitUntil(() => !!page.shadowRoot!.querySelector('[role=alert]'));
    overrides[path] = {};
    click(page, 'Save rule');
    expect(await saved('/tool-configurations')).to.include({
      tool_source: 'agent',
      mcp_server_id: null,
    });
    expect(
      fetch
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/tool-configurations'))
    ).to.have.length(1);
  });
  it('rejects shared servers and unavailable catalogues before presenting an editor', async () => {
    overrides['mcp-servers'] = [{ id: 'payments', is_shared: true }];
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, url);
    await waitUntil(() => page.shadowRoot!.textContent!.includes('read-only'));
    overrides.tools = new Response('', { status: 500 });
    enter(page, url + '&draft=next');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes('Failed to fetch tools')
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('does not substitute a different activity or use a redacted payload', async () => {
    overrides['audit-logs/event'] = {
      id: 'event',
      action: 'tool_call',
      resource_id: tool.name,
      details: { tool_args: { secret: '***REDACTED***' } },
    };
    const page = await fixture<ToolRulePage>(
      html`<tool-rule-page></tool-rule-page>`
    );
    enter(page, 'from_activity=event');
    await waitUntil(() =>
      page.shadowRoot!.textContent!.includes(
        'original arguments are unavailable'
      )
    );
    expect(page.shadowRoot!.querySelector('fieldset')).to.be.null;
  });
  it('allows only one explicit class of current writes and retries just the unsaved tools', async () => {
    const write = { ...tool, name: 'issue_credit', config_id: 'credit' };
    overrides.tools = [
      tool,
      write,
      { ...tool, name: 'get_record', read_only_hint: true },
    ];
    const page = await mount('server=payments');
    const root = page.shadowRoot!;
    [...root.querySelectorAll('button')]
      .find((b) => b.textContent!.includes('Select tools that change'))!
      .click();
    await page.updateComplete;
    expect(root.querySelectorAll('input:checked')).to.have.length(2);
    overrides['tool-configurations/credit/access-rules'] = new Response('{}', {
      status: 403,
    });
    enter(page, 'server=payments&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    const toggles = root.querySelectorAll<HTMLButtonElement>(
      '.effect button[aria-expanded]'
    );
    expect(toggles).to.have.length(2);
    expect(root.querySelector('rule-call-preview')).to.be.null;
    toggles[0].click();
    await page.updateComplete;
    expect(root.querySelectorAll('rule-call-preview')).to.have.length(1);
    toggles[1].click();
    await page.updateComplete;
    expect(root.querySelectorAll('rule-call-preview')).to.have.length(1);
    expect(toggles[0].getAttribute('aria-expanded')).to.equal('false');
    expect(toggles[1].getAttribute('aria-expanded')).to.equal('true');
    click(page, 'Save 2 rules');
    await waitUntil(() => root.textContent!.includes('1 saved.'));
    expect(root.querySelector('.summary')!.textContent).to.contain(
      'issue_credit'
    );
    overrides['tool-configurations/credit/access-rules'] = {};
    click(page, 'Save rule');
    await waitUntil(() => go.called);
    expect(
      fetch
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/configured/access-rules'))
    ).to.have.length(1);
  });
  it('loads inspection presets for the selected code tool and reports lookup failures', async () => {
    overrides.tools = [{ ...tool, free_form_code: true }];
    overrides['mcp-servers/payments/rule-suggestions'] = new Response('{}', {
      status: 503,
    });
    const page = await mount(url);
    const presets = page.shadowRoot!.querySelector('code-rule-presets')!;
    await waitUntil(
      () => !!presets.shadowRoot!.querySelector('[role="alert"]')
    );
    const request = fetch
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/rule-suggestions'))!;
    expect(JSON.parse(request.args[1].body).code_tool).to.equal(tool.name);
  });
  for (const refused of [false, true]) {
    it(`proposes a model rule without a direct write (refused: ${refused})`, async () => {
      overrides.features = { features: { rbac: true } };
      overrides['auth/users/me'] = {
        id: 'reader',
        account_id: 'account',
        permissions: ['view_policies'],
      };
      overrides['policies/model-io-rules'] = { rules: [] };
      overrides['policies/proposals'] = refused
        ? Response.json({ detail: 'Review unavailable' }, { status: 403 })
        : { id: 'pending', status: 'pending' };
      const page = await mount('draft=model&step=when');
      const root = page.shadowRoot!;
      await waitUntil(() => !!root.querySelector('[data-detector]'));
      click(page, 'Conditions');
      await page.updateComplete;
      click(page, 'Flag prompt injection');
      enter(page, 'draft=model&step=decision');
      await waitUntil(() => !!root.querySelector('button.notify'));
      click(page, 'Notify');
      enter(page, 'draft=model&step=check');
      await waitUntil(() => !!root.querySelector('.summary'));
      click(page, 'Propose change');
      if (refused) {
        await waitUntil(() => root.textContent!.includes('Review unavailable'));
        expect(go.called).to.be.false;
      } else {
        expect(await saved('/policies/proposals')).to.include({
          op: 'add',
          model_id: 'flag-injection',
        });
      }
      const writes = fetch
        .getCalls()
        .filter((c) => c.args[1]?.method && c.args[1].method !== 'GET');
      expect(writes.map((c) => c.args[0])).to.deep.equal([
        '/api/v1/policies/proposals',
      ]);
      expect(fetch.getCalls().some((c) => String(c.args[0]).endsWith('/tools')))
        .to.be.false;
    });
  }

  it('creates model presets, allows Notify and keeps it out of tool decisions', async () => {
    const page = await mount('draft=model');
    const root = page.shadowRoot!;
    click(page, 'Model requests');
    enter(page, 'draft=model&step=when');
    await waitUntil(() => !!root.querySelector('[data-detector]'));
    click(page, 'Conditions');
    await page.updateComplete;
    click(page, 'Block PII in prompts');
    await page.updateComplete;
    expect(root.textContent).to.contain('model.id').and.contain('model.name');
    expect(root.querySelector<HTMLInputElement>('[data-detector=pii]')!.checked)
      .to.be.true;
    click(page, 'Flag prompt injection');
    enter(page, 'draft=model&step=decision');
    await waitUntil(() => !!root.querySelector('button.notify'));
    click(page, 'Notify');
    enter(page, 'draft=model&step=check');
    await waitUntil(() => !!root.querySelector('.summary'));
    click(page, 'Save rule');
    const body = await saved('/model-io-rules');
    expect(body).to.include({ id: 'flag-injection', approval_workflow: null });
    expect(body.conditions).to.deep.equal([
      {
        expression: 'injection.score > 0.7',
        action: 'notify',
        condition_type: 'simple',
      },
    ]);
    expect(body.detectors).to.deep.equal({ injection: true });
    const toolPage = await mount(url + '&step=decision');
    expect(toolPage.shadowRoot!.querySelector('button.notify')).to.be.null;
  });
  it('carries imported detectors, descriptions, timeouts and later conditions through a model edit and repairs CEL types', async () => {
    const rule = {
      id: 'review-text',
      target: 'model.request',
      description: 'Content',
      approval_workflow: 'Finance',
      detector_timeout_ms: 30000,
      on_detector_timeout: 'allow',
      redact_upstream: true,
      detectors: {
        pii: { types: ['email'] },
        moderation: { backend: 'local' },
        classifier: { name: 'example' },
      },
      conditions: [
        {
          description: 'Check',
          expression: 'request.text.contains("test")',
          condition_type: 'simple',
          action: 'deny',
        },
        {
          expression: 'pii.types_found[0] == "email"',
          action: 'redact',
          condition_type: 'simple',
        },
        {
          expression: 'request.text.contains("review")',
          action: 'require_approval',
          condition_type: 'cel',
        },
      ],
    };
    overrides['policies/model-io-rules'] = { rules: [rule] };
    const page = await mount('model=review-text&step=check');
    const root = page.shadowRoot!;
    expect(root.querySelector('input')!.readOnly).to.be.true;
    click(page, 'Save rule');
    const body = await saved('/model-io-rules/review-text');
    expect(body).to.deep.include({
      ...rule,
      conditions: rule.conditions.map((c) => ({ ...c, condition_type: 'cel' })),
    });
  });
  it('requires an active classifier and upstream rewriting for classifier redaction', async () => {
    overrides['policies/export'] = new Response(
      'sensitive_data:\n  detectors:\n    classifiers:\n      - name: example\n        model: local\n        policy: Check content\n'
    );
    const page = await mount('draft=check');
    click(page, 'Model requests');
    enter(page, 'draft=check&step=when');
    const root = page.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-detector=classifier]'));
    root.querySelector<HTMLInputElement>('[data-detector=classifier]')!.click();
    await page.updateComplete;
    click(page, 'Continue');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'Pick a classifier'
    );
    const select = root.querySelector('select')!;
    select.value = 'example';
    select.dispatchEvent(new Event('change'));
    enter(page, 'draft=check&step=decision');
    await waitUntil(() => !!root.querySelector('button.redact'));
    click(page, 'Redact');
    await page.updateComplete;
    click(page, 'Check rule');
    await page.updateComplete;
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'rewriting flagged'
    );
    root.querySelector('input')!.click();
    await page.updateComplete;
    click(page, 'Check rule');
    expect(go.called).to.be.true;
  });
  it('offers catalog hints, schema suggestions, free-form keys and a manual simulation', async () => {
    overrides.tools = [
      {
        ...tool,
        schema: {
          properties: {
            operation: { type: 'string', examples: ['Create'] },
            metadata: { type: 'object' },
          },
        },
      },
    ];
    overrides['mcp-servers/payments/catalog-entry'] = {
      hints: [
        {
          tool: tool.name,
          label: 'a write',
          argument: 'operation',
          values: ['Create', 'Update'],
        },
      ],
    };
    const page = await mount(url);
    click(page, 'Conditions');
    const root = page.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('a write'));
    click(page, 'a write');
    await page.updateComplete;
    expect(
      root.querySelector<HTMLInputElement>('[aria-label="Value 1"]')!.value
    ).to.equal('Create, Update');
    const select = root.querySelector<HTMLSelectElement>(
      '[aria-label="Argument 1"]'
    )!;
    select.value = 'metadata';
    select.dispatchEvent(new Event('change'));
    await page.updateComplete;
    expect(root.textContent).to.include('Key in metadata');
    input(root.querySelector<HTMLInputElement>('.row input')!, 'region.code');
    await page.updateComplete;
    input(
      root.querySelector<HTMLInputElement>('[aria-label="Value 1"]')!,
      'east'
    );
    enter(page, url + '&step=check');
    await waitUntil(() => !!root.querySelector('policy-simulator'));
    expect(root.querySelector('details pre')!.textContent).to.equal(
      'args.metadata["region.code"] == "east"'
    );
  });
});
