import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { emulateMedia, sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { currentConsoleSession } from '../../console-session';
import { Router, type RouterLocation } from '../../router';
import {
  endTestSession,
  startTestSession,
} from '../../test-helpers/console-session';
import './policies-view';
import './tool-rule-page';
import type { RuleDirectory } from '../../components/rule-directory';
import type { PoliciesView } from './policies-view';
import type { ToolRulePage } from './tool-rule-page';

const original = location.href;
const coverage = '/console/rules?editor=advanced';
const permissions = [
  'view_policies',
  'view_tools',
  'view_mcp_servers',
  'view_approvals',
];
const manager = ['view_policies', 'manage_policies'];
const flow = { id: 'ops', name: 'Operations', is_default: true };
const rule = {
  id: 'review',
  action: 'require_approval',
  approval_workflow_id: flow.id,
  condition_type: 'simple',
  condition_expression: 'true',
  priority: 0,
  is_enabled: true,
};
const tool = {
  source: 'mcp',
  source_id: 'store',
  source_name: 'Inventory',
  name: 'list_items',
  config_id: 'items',
  schema: { properties: {} },
  is_enabled: true,
  access_rules: [rule],
};
const model = {
  id: 'output',
  enabled: true,
  target: 'model.response',
  conditions: [
    { action: 'deny', expression: 'true', condition_type: 'simple' },
  ],
};

describe('Exact rule proposal routing', () => {
  let go: sinon.SinonStub;
  let replies: Record<string, unknown>;
  let reads: string[];
  let writes: { path: string; body: unknown }[];

  function grants(values: string[]): void {
    currentConsoleSession()!.permissions = values;
    replies['/auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      permissions: values,
    };
  }

  beforeEach(async () => {
    await emulateMedia({ reducedMotion: 'reduce' });
    invalidateApiCaches();
    startTestSession(true);
    localStorage.setItem('accessToken', 'synthetic');
    go = sinon.stub(Router, 'go').returns(false);
    reads = [];
    writes = [];
    replies = {
      '/features': { features: { rbac: true } },
      '/tools/rules': [tool],
      '/tools': [tool],
      '/mcp-servers': [{ id: 'store', name: 'Inventory' }],
      '/policies/model-io-rules': { rules: [model] },
      '/approval-routes': [flow],
      '/account/governance-defaults': { defaults: {} },
      '/policies/export': new Response('version: "1.0"\n'),
      '/console/rules/index': { items: [], nextCursor: null },
    };
    grants(permissions);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace('/api/v1', '');
      const method =
        init?.method ?? (input instanceof Request ? input.method : 'GET');
      if (method !== 'GET') {
        writes.push({ path, body: JSON.parse(String(init?.body ?? '{}')) });
        return path === '/policies/proposals'
          ? Response.json(
              { id: 'proposed', status: 'pending' },
              { status: 201 }
            )
          : Response.json({}, { status: 403 });
      }
      reads.push(path + url.search);
      if (url.searchParams.has('count'))
        return Response.json({ matched: 0, total: 0 });
      const data = (await replies[path]) ?? [];
      return data instanceof Response ? data.clone() : Response.json(data);
    });
  });
  afterEach(async () => {
    sinon.restore();
    endTestSession();
    history.replaceState(null, '', original);
    localStorage.removeItem('accessToken');
    sessionStorage.clear();
    invalidateApiCaches();
    await emulateMedia({ reducedMotion: 'no-preference' });
  });

  async function rules(path: string): Promise<ShadowRoot> {
    history.replaceState(null, '', path);
    const page = await fixture<PoliciesView>(
      html`<policies-view></policies-view>`
    );
    await waitUntil(() => !page['_loading']);
    await page.updateComplete;
    const directory =
      page.shadowRoot!.querySelector<RuleDirectory>('rule-directory');
    if (directory) {
      await waitUntil(() => directory['features'].rbac !== undefined);
      await directory.updateComplete;
    }
    return directory?.shadowRoot ?? page.shadowRoot!;
  }

  async function destination(): Promise<URL> {
    await waitUntil(() => go.called);
    const address = new URL(go.lastCall.args[0], location.origin);
    go.resetHistory();
    expect(address.pathname).to.equal('/console/rules/edit');
    return address;
  }

  async function enter(
    address: URL,
    page?: ToolRulePage
  ): Promise<ToolRulePage> {
    history.replaceState(null, '', address);
    const view =
      page ??
      (await fixture<ToolRulePage>(html`<tool-rule-page></tool-rule-page>`));
    await view.onAfterEnter({
      searchParams: address.searchParams,
    } as RouterLocation);
    await waitUntil(
      () =>
        view['ready'] ||
        !!view['error'] ||
        !!view.shadowRoot!.querySelector('write-rule')
    );
    await view.updateComplete;
    return view;
  }

  for (const extra of [[], ['propose_rule_changes']]) {
    it(
      'offers tool proposals while retaining model edits with ' + extra.join(),
      async () => {
        grants([...permissions, 'manage_policies', ...extra]);
        replies['/tools/rules'] = [
          { ...tool, access_rules: [], approval_workflow_id: flow.id },
        ];
        const root = await rules(coverage + '&server=store');
        expect(root.textContent).to.contain('Tool default (route only)');
        const action = root.querySelector<HTMLElement>(
          '.access-rule-card sl-button'
        )!;
        expect(action.textContent).to.contain('Propose rule');
        action.click();
        const address = await destination();
        expect(Object.fromEntries(address.searchParams)).to.include({
          caller: 'member',
          tool: tool.name,
          source: tool.source_id,
          step: 'scope',
          intent: 'propose',
        });
        const page = await enter(address);
        expect(page['draft'].caller).to.deep.include({
          kind: 'member',
          id: '',
        });
        expect(page['fullProposal']).to.equal(!!extra.length);
        expect(page['proposing']).to.be.true;
        expect(page.shadowRoot!.textContent).to.contain('manage_tools');
        expect(writes).to.be.empty;
      }
    );
  }

  for (const [description, kind, id, action] of [
    ['Allow list_items for my user only', 'member', 'reader', 'allow'],
    ['Ask for agent Runner', 'agent', 'runner', 'require_approval'],
    ['Deny list_items for client Desktop', 'client', 'reader:desktop', 'deny'],
  ]) {
    it('starts a scoped draft from ' + description, async () => {
      grants([
        ...permissions,
        'manage_policies',
        'manage_tools',
        'view_agents',
        'manage_own_agents',
      ]);
      replies['/scoped-rules/agents'] = [{ id: 'runner', name: 'Runner' }];
      replies['/connected-mcp-clients'] = [
        {
          client_name: 'Desktop',
          client_id: 'desktop',
          user_name: 'Me',
          user_id: 'reader',
        },
      ];
      const root = await rules('/console/rules');
      root.querySelector<HTMLElement>('#generate-policy')!.click();
      const dialog = root.querySelector('policy-generate-dialog')!;
      await waitUntil(() => dialog.open);
      const input = dialog.shadowRoot!.querySelector('sl-textarea')!;
      input.value = description;
      input.dispatchEvent(new Event('sl-input'));
      await dialog.updateComplete;
      dialog
        .shadowRoot!.querySelector<HTMLElement>('sl-button[variant=primary]')!
        .click();
      const address = await destination();
      expect(address.search).not.to.contain(description.split(' ').pop()!);
      const page = await enter(address);
      await waitUntil(() => page['draft'].caller?.id === id);
      expect(page['draft'].caller?.kind).to.equal(kind);
      expect(page['draft'].action).to.equal(action);
      if (description.includes(tool.name))
        expect(page['draft'].keys).to.have.length(1);
      expect(page['canModels']).to.be.false;
      expect(writes).to.be.empty;
    });
  }

  for (const direct of [false, true]) {
    it(
      'links workflow defaults from the rule directory, direct=' + direct,
      async () => {
        grants([
          ...permissions,
          'manage_policies',
          ...(direct ? ['manage_tools'] : []),
        ]);
        const root = await rules('/console/rules');
        const directory = root.host as RuleDirectory;
        const row = directory['row']({
          name: tool.name,
          tool_name: tool.name,
          tool_source: 'mcp',
          source: 'Inventory',
          mcp_server_id: tool.source_id,
          action: 'require_approval',
          id: 'config',
          tool_default: true,
        } as Parameters<(typeof directory)['row']>[0]);
        const params = new URL(row.href, location.origin).searchParams;
        expect(row.name).to.equal(tool.name);
        expect(params.has('rule')).to.be.false;
        expect(params.get('caller')).to.equal('member');
        expect(params.get('intent')).to.equal(direct ? null : 'propose');
        const page = await enter(new URL(row.href, location.origin));
        expect(page['proposing']).to.equal(!direct);
        expect(page['draft'].caller?.kind).to.equal('member');
      }
    );
  }

  it('carries the exact card through the steps and sends one reviewed replacement', async () => {
    const back = coverage + '&server=store#rules';
    const root = await rules(back);
    const button = root.querySelector<HTMLElement>(
      '.access-rule-card sl-button'
    )!;
    button.focus();
    await sendKeys({ press: 'Enter' });
    const address = await destination();
    expect(Object.fromEntries(address.searchParams)).to.include({
      source: 'store',
      tool: 'list_items',
      rule: 'review',
      step: 'when',
      editor: 'advanced',
      back,
    });
    const page = await enter(address);
    const editor = page.shadowRoot!;
    expect(editor.querySelector('write-rule')).to.be.null;
    for (const step of ['decision', 'check']) {
      editor.querySelector<HTMLElement>('footer .primary')!.click();
      const next = await destination();
      expect(next.searchParams.get('step')).to.equal(step);
      expect(next.searchParams.get('editor')).to.equal('advanced');
      await enter(next, page);
      await waitUntil(
        () => !!editor.querySelector('h2[data-motion="' + step + '"]')
      );
    }
    expect(writes).to.be.empty;
    const description = editor.querySelector<HTMLTextAreaElement>('textarea')!;
    description.value = 'Review item requests';
    description.dispatchEvent(new Event('input'));
    const submit = editor.querySelector<HTMLElement>('footer .primary')!;
    submit.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => editor.textContent!.includes('Pending review'));
    expect(writes.map((w) => w.path)).to.eql(['/policies/proposals']);
    expect(writes[0].body).to.deep.include({
      expected_targets: [{ server_id: 'store', config_id: 'items', rule }],
      workflow_id: flow.id,
    });
    const { operations } = writes[0].body as {
      operations: { rule: unknown }[];
    };
    expect(operations).to.have.length(1);
    expect(operations[0]).to.include({
      op: 'replace',
      index: 0,
      tool: tool.name,
      server: tool.source_name,
    });
    expect(operations[0].rule).to.include({
      description: description.value,
      approval_workflow: flow.name,
    });
    expect(editor.querySelector('a.back')?.getAttribute('href')).to.equal(back);
    expect(reads.filter((p) => p.startsWith('/policies/proposals'))).to.eql([
      '/policies/proposals/mine?offset=0',
    ]);
  });

  for (const access of [
    permissions,
    [...permissions, 'manage_tools'],
    ['view_policies'],
  ]) {
    it(
      'opens proposal creation from Rules with ' + access.join(', '),
      async () => {
        grants(access);
        const root = await rules('/console/rules?q=items#list');
        expect(root.textContent).not.to.contain('Write a rule');
        expect(root.textContent!.includes('Describe a change')).to.equal(
          access.includes('view_tools')
        );
        const action = root.querySelector<HTMLElement>(
          'header [variant=primary]'
        );
        expect(action?.textContent?.trim()).to.equal('Propose rule');
        action!.click();
        const address = await destination();
        expect(Object.fromEntries(address.searchParams)).to.include({
          editor: 'advanced',
          step: 'scope',
          back: '/console/rules?q=items#list',
        });
        const page = await enter(address);
        const choices =
          page.shadowRoot!.querySelectorAll<HTMLButtonElement>(
            '.options button'
          );
        expect(choices[0].disabled).to.equal(!access.includes('view_tools'));
        expect(choices[1].disabled || choices[2].disabled).to.be.false;
        expect(page.shadowRoot!.textContent).to.contain('proposal');
        expect(writes).to.be.empty;
      }
    );
  }

  for (const path of ['/console/rules', coverage]) {
    it(
      'sends only a scoped proposal from a reader description on ' + path,
      async () => {
        const root = await rules(path);
        reads = []; // Classic loads the policy summary with the page.
        root.querySelector<HTMLElement>('#generate-policy')!.click();
        const dialog = root.querySelector('policy-generate-dialog')!;
        await waitUntil(() => dialog.open);
        const input = dialog.shadowRoot!.querySelector('sl-textarea')!;
        const submit = dialog.shadowRoot!.querySelector(
          'sl-button[variant=primary]'
        ) as HTMLElementTagNameMap['sl-button'];
        input.value = 'Allow list_items';
        input.dispatchEvent(new Event('sl-input'));
        await dialog.updateComplete;
        expect(submit.disabled).to.be.true;
        expect(dialog.shadowRoot!.querySelector('sl-tab-group')).to.be.null;
        input.value += ' for my user only';
        input.dispatchEvent(new Event('sl-input'));
        await dialog.updateComplete;
        expect(submit.disabled).to.be.false;
        submit.click();
        const address = await destination();
        expect(address.searchParams.get('intent')).to.equal('propose');
        expect(address.searchParams.get('caller')).to.equal('me');
        expect(reads.some((p) => p.startsWith('/policies/export'))).to.be.false;
        const page = await enter(address);
        const editor = page.shadowRoot!;
        for (const step of ['when', 'decision', 'check']) {
          editor.querySelector<HTMLElement>('footer .primary')!.click();
          const next = await destination();
          expect(next.searchParams.get('step')).to.equal(step);
          await enter(next, page);
          await waitUntil(
            () => !!editor.querySelector('h2[data-motion="' + step + '"]')
          );
        }
        expect(writes).to.be.empty;
        editor.querySelector<HTMLElement>('footer .primary')!.click();
        await waitUntil(() => editor.textContent!.includes('Pending review'));
        expect(writes.map((w) => w.path)).to.eql(['/policies/proposals']);
        expect(
          (writes[0].body as { member_rule: unknown }).member_rule
        ).to.deep.include({
          member_id: 'reader',
          member_only: true,
          action: 'allow',
          ids: ['store/list_items'],
        });
      }
    );
  }

  it('opens the current policy directly and returns focus without leaving Rules', async () => {
    grants([...permissions, 'manage_tools', 'manage_policies']);
    const root = await rules('/console/rules?q=items#list');
    const trigger = root.querySelector<HTMLElement>('header #generate-policy')!;
    expect(trigger?.textContent?.trim()).to.equal('Describe a change');
    expect(trigger.closest('sl-dropdown')).to.be.null;
    expect(
      root.querySelector('header [variant=primary]')?.textContent
    ).to.equal('Write a rule');
    const advanced = root.querySelector(
      'sl-menu-item[value="/console/rules/edit?editor=advanced"]'
    );
    expect(advanced?.textContent?.trim()).to.equal(
      'Advanced conditions and past calls'
    );
    expect(reads).not.to.include('/policies/export?format=yaml');
    for (const revision of ['first', 'second']) {
      const yaml = 'version: "1.0"\nmetadata:\n  name: ' + revision;
      replies['/policies/export'] = new Response(yaml);
      trigger.focus();
      await sendKeys({ press: 'Enter' });
      const dialog = root.querySelector('policy-generate-dialog')!;
      await waitUntil(
        () => dialog.shadowRoot!.activeElement?.localName === 'sl-textarea'
      );
      expect(dialog.currentYaml).to.equal(yaml);
      expect(dialog.workflows).to.eql([flow]);
      expect(dialog.scopeTool).to.equal('');
      await sendKeys({ press: 'Escape' });
      await waitUntil(() => !dialog.open && root.activeElement === trigger);
    }
    expect(location.search + location.hash).to.equal('?q=items#list');
    expect(go.called).to.be.false;
    expect(writes).to.be.empty;
  });

  it('opens a policy-only draft without tool or workflow reads and retires it on revocation', async () => {
    grants(manager);
    const root = await rules('/console/rules');
    root.querySelector<HTMLElement>('#generate-policy')!.click();
    await waitUntil(() => !!root.querySelector('policy-generate-dialog')?.open);
    expect(reads).not.to.include('/approval-routes?include_generated=false');
    expect(reads.some((path) => path.startsWith('/tools'))).to.be.false;
    currentConsoleSession()!.cache.dispose();
    await waitUntil(() => !root.querySelector('policy-generate-dialog'));
    expect(root.querySelector('#generate-policy')).to.be.null;
    expect(writes).to.be.empty;
  });

  it('refuses a stale policy grant before reading the export', async () => {
    grants(manager);
    const root = await rules('/console/rules');
    replies['/auth/users/me'] = {
      id: 'reader',
      account_id: 'account',
      permissions: ['view_policies'],
    };
    root.querySelector<HTMLElement>('#generate-policy')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('#generate-policy')).to.be.null;
    expect(reads).not.to.include('/policies/export?format=yaml');
    expect(writes).to.be.empty;
  });

  it('withdraws the policy entry when the export is refused', async () => {
    grants(manager);
    const root = await rules('/console/rules');
    replies['/policies/export'] = new Response('', { status: 403 });
    root.querySelector<HTMLElement>('#generate-policy')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('#generate-policy, policy-generate-dialog')).to.be
      .null;
    expect(writes).to.be.empty;
  });

  it('ignores a late export after the permission revision changes', async () => {
    grants(manager);
    const root = await rules('/console/rules');
    let finish!: (response: Response) => void;
    replies['/policies/export'] = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    root.querySelector<HTMLElement>('#generate-policy')!.click();
    await waitUntil(() => reads.includes('/policies/export?format=yaml'));
    currentConsoleSession()!.cache.dispose();
    finish(new Response('version: "1.0"'));
    await new Promise(requestAnimationFrame);
    expect(root.querySelector('policy-generate-dialog')).to.be.null;
    expect(writes).to.be.empty;
  });

  it('keeps native creation and editing for an authorized writer', async () => {
    grants([...permissions, 'manage_tools', 'manage_policies']);
    const root = await rules(coverage + '&server=store');
    for (const selector of [
      '.coverage-header sl-menu-item',
      '.access-rule-card sl-menu-item',
    ]) {
      root.querySelector<HTMLElement>(selector)!.click();
      const { searchParams } = await destination();
      expect(searchParams.has('editor')).to.be.false;
      expect(searchParams.has('intent')).to.be.false;
    }
    expect(writes).to.be.empty;
  });

  it('keeps readers read-only when proposals are unavailable', async () => {
    replies['/features'] = { features: { rbac: false } };
    const root = await rules('/console/rules');
    expect(root.textContent).not.to.contain('Propose rule');
    expect(root.textContent).not.to.contain('Write a rule');
    expect(writes).to.be.empty;
  });

  it('refuses a proposal link if fresh permissions now allow direct edits', async () => {
    grants(['view_policies']);
    const root = await rules(coverage);
    root.querySelector<HTMLElement>('.access-rule-card sl-button')!.click();
    const address = await destination();
    expect(address.searchParams.get('model')).to.equal('output');
    grants(manager);
    const page = await enter(address);
    expect(!!page.shadowRoot!.querySelector('fieldset,write-rule')).to.be.false;
    expect(page.shadowRoot!.textContent).not.to.include('Save rule');
    expect(writes).to.be.empty;
  });

  it('keeps a denied tool out of the editor and never redirects to a different target', async () => {
    const root = await rules(coverage + '&server=store');
    root.querySelector<HTMLElement>('.access-rule-card sl-button')!.click();
    replies['/mcp-servers'] = new Response('', { status: 403 });
    const page = await enter(await destination());
    expect(page.shadowRoot!.textContent).to.contain('unavailable or read-only');
    expect(!!page.shadowRoot!.querySelector('fieldset,write-rule')).to.be.false;
    expect(writes).to.be.empty;
  });

  it('keeps the manager queue independent and opens model creation without approval reads', async () => {
    grants(manager);
    const root = await rules('/console/rules?proposal=pending');
    expect(root.querySelector('policy-proposals')).to.exist;
    expect(reads).to.include('/policies/proposals?proposal=pending');
    expect(
      reads.some(
        (path) =>
          path.includes('/tools') ||
          path.includes('/approval-routes?include_generated=false')
      )
    ).to.be.false;
    (root.host.getRootNode() as ShadowRoot).host.remove();
    const header = await rules(coverage);
    header.querySelector<HTMLElement>('.coverage-header sl-menu-item')!.click();
    const page = await enter(await destination());
    expect(page.shadowRoot!.textContent).to.contain('Model requests');
    expect(page.shadowRoot!.querySelector('write-rule')).to.be.null;
    expect(reads).not.to.include('/approval-routes?include_generated=false');
    expect(writes).to.be.empty;
  });

  for (const failed of [false, true]) {
    it(
      'keeps a non-approval model rule editable with workflow access ' +
        (failed ? 'refused' : 'absent'),
      async () => {
        grants(failed ? [...manager, 'view_approvals'] : manager);
        replies['/approval-routes'] = new Response('', {
          status: 403,
        });
        const root = await rules(coverage);
        expect(root.querySelector('.access-rule-card')).to.exist;
        root
          .querySelector<HTMLElement>('.access-rule-card sl-menu-item')!
          .click();
        const page = await enter(await destination());
        expect(page.shadowRoot!.querySelector('fieldset')).to.exist;
        expect(page.shadowRoot!.textContent).not.to.contain('Propose change');
        expect(
          reads.includes('/approval-routes?include_generated=false')
        ).to.equal(failed);
        expect(writes).to.be.empty;
      }
    );
  }

  it('rejects a stale model that acquired a workflow after opening', async () => {
    grants(manager);
    const page = await enter(
      new URL('/console/rules/edit?model=output&step=check', location.origin)
    );
    const root = page.shadowRoot!;
    replies['/policies/model-io-rules'] = {
      rules: [
        {
          ...model,
          approval_workflow: flow.name,
          conditions: [{ action: 'require_approval', expression: 'true' }],
        },
      ],
    };
    root.querySelector<HTMLElement>('footer .primary')!.click();
    await waitUntil(() => root.textContent!.includes('model rule changed'));
    expect(writes).to.be.empty;
  });

  it('keeps a required workflow read failure from enabling a direct edit', async () => {
    grants([...manager, 'view_approvals']);
    replies['/approval-routes'] = new Response('', {
      status: 503,
    });
    replies['/policies/model-io-rules'] = {
      rules: [
        {
          ...model,
          approval_workflow: flow.name,
          conditions: [{ action: 'require_approval', expression: 'true' }],
        },
      ],
    };
    const page = await enter(
      new URL('/console/rules/edit?model=output&step=check', location.origin)
    );
    expect(page.shadowRoot!.textContent).to.contain('verify the route');
    expect(!!page.shadowRoot!.querySelector('fieldset,button')).to.be.false;
    expect(writes).to.be.empty;
  });

  it('keeps a saved workflow when editing an unrelated field', async () => {
    grants([...manager, 'view_approvals']);
    replies['/policies/model-io-rules'] = {
      rules: [{ ...model, approval_workflow: flow.name }],
    };
    const page = await enter(
      new URL('/console/rules/edit?model=output&step=check', location.origin)
    );
    expect(page['modelRule'].approval_workflow).to.equal(flow.name);
    expect(writes).to.be.empty;
  });

  it('cannot drop an unresolved workflow needed by a later model condition', async () => {
    grants(['view_policies']);
    replies['/policies/model-io-rules'] = {
      rules: [
        {
          ...model,
          approval_workflow: 'Operations',
          conditions: [
            ...model.conditions,
            { action: 'require_approval', expression: 'false' },
          ],
        },
      ],
    };
    const page = await enter(
      new URL('/console/rules/edit?model=output&step=check', location.origin)
    );
    const root = page.shadowRoot!;
    root.querySelector<HTMLElement>('footer .primary')!.click();
    await waitUntil(() => go.called || !!writes.length);
    expect(go.called).to.be.true;
    expect(writes).to.be.empty;
    expect(root.textContent).to.contain('route');
  });
});
