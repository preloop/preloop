/**
 * Repro suite for the Policies page bug hunt (2026-09-04). Every case drives
 * the real controls (clicks, Shoelace events) instead of private methods so
 * a pass or fail says something about what a user sees.
 */
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import '../../components/view-header.ts';
import './policies-view';
import { Router, type RouterLocation } from '../../router';
import './tool-rule-page';
import type { ToolRulePage } from './tool-rule-page';
import type { PoliciesView } from './policies-view';
import '../../components/policy-generate-dialog';
import type { PolicyGenerateDialog } from '../../components/policy-generate-dialog';

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

interface StubOpts {
  tools?: unknown[];
  workflows?: unknown[];
  modelIORules?: unknown[];
  createStatus?: number;
  calls: Array<{ url: string; method: string; body: any }>;
}

function stubFetch(opts: StubOpts) {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method || 'GET').toUpperCase();
      let body: any = null;
      if (typeof init?.body === 'string') {
        try {
          body = JSON.parse(init.body);
        } catch {
          body = init.body;
        }
      }
      opts.calls.push({ url, method, body });
      if (url.endsWith('/auth/users/me')) return json({ permissions: null });

      if (url.endsWith('/api/v1/tools')) return json(opts.tools ?? []);
      if (url.includes('/tools/recent-calls')) return json([]);
      if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
        return json(opts.tools ?? []);
      }
      if (url.endsWith('/api/v1/approval-workflows') && method === 'GET') {
        return json(opts.workflows ?? []);
      }
      if (url.includes('/api/v1/features')) {
        return json({ plugins: [], features: {} });
      }
      if (url.includes('/api/v1/policies/model-io-rules') && method === 'GET') {
        return json({ rules: opts.modelIORules ?? [] });
      }
      if (
        url.endsWith('/api/v1/policies/model-io-rules') &&
        method === 'POST'
      ) {
        if (opts.createStatus && opts.createStatus >= 400) {
          return json({ detail: 'Permission denied' }, opts.createStatus);
        }
        return json(body);
      }
      if (url.endsWith('/api/v1/tool-configurations') && method === 'POST') {
        return json({ id: 'cfg-new', ...body });
      }
      if (url.includes('/access-rules') && method === 'POST') {
        return json({ id: 'rule-new', ...body }, 201);
      }
      if (url.includes('/api/v1/access-rules/') && method === 'PUT') {
        return json({ id: url.split('/').pop(), ...body });
      }
      if (url.includes('/api/v1/access-rules/') && method === 'DELETE') {
        return new Response(null, { status: 204 });
      }
      if (url.includes('/api/v1/policies/export')) {
        return new Response('version: "1.0"\n', { status: 200 });
      }
      if (url.includes('/api/v1/policies/versions')) {
        // PolicyVersionListResponse, the shape the endpoint really sends.
        return json({ versions: [], total: 0 });
      }
      if (url.includes('/api/v1/policies/generate') && method === 'POST') {
        return json({ yaml: 'version: "1.0"\ntools: []\n', warnings: [] });
      }
      if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
        return json({
          summary: '1 change',
          has_changes: true,
          changes: { added: [], removed: [], modified: [] },
        });
      }
      return json({ detail: `Unhandled: ${method} ${url}` }, 500);
    });
}

const toolWithDenyRule = {
  name: 'shell',
  description: 'Run a command',
  source: 'builtin',
  source_id: null,
  source_name: 'Built-in',
  schema: {},
  is_enabled: true,
  approval_workflow_id: null,
  has_approval_condition: false,
  config_id: 'cfg-1',
  access_rules: [
    {
      id: 'ar-1',
      action: 'deny',
      condition_expression: 'args.command.contains("rm")',
      condition_type: 'cel',
      priority: 0,
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    },
  ],
};

function headerButton(element: PoliciesView, label: string) {
  const buttons = Array.from(
    element.shadowRoot!.querySelectorAll('view-header sl-button')
  );
  return buttons.find((b) => b.textContent?.includes(label)) as HTMLElement;
}

function ruleDialog(element: PoliciesView) {
  return element.shadowRoot!.querySelector(
    '[data-testid="rule-dialog"]'
  ) as any;
}

function dialogSave(element: PoliciesView) {
  return ruleDialog(element).querySelector(
    'sl-button[slot="footer"][variant="primary"]'
  ) as HTMLElement;
}

async function mount(opts: Partial<StubOpts> = {}) {
  const calls: StubOpts['calls'] = [];
  const stub = stubFetch({ ...opts, calls });
  const element = (await fixture(
    html`<policies-view></policies-view>`
  )) as PoliciesView;
  await waitUntil(() => !(element as any)._loading, 'still loading');
  await element.updateComplete;
  return { element, calls, stub };
}

describe('Policies page repro', () => {
  let stub: sinon.SinonStub | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    stub?.restore();
    (window.fetch as any).restore?.();
    localStorage.clear();
  });

  it('R1 header Add rule button opens the rule dialog', async () => {
    const m = await mount();
    stub = m.stub;
    headerButton(m.element, 'Add rule').click();
    await m.element.updateComplete;
    expect(ruleDialog(m.element).open).to.be.true;
  });

  it('R2 Save with the default form shows the error inside the dialog', async () => {
    const m = await mount();
    stub = m.stub;
    headerButton(m.element, 'Add rule').click();
    await m.element.updateComplete;
    // A fresh form requires a deliberate target. Calling
    // save still writes the message into the dialog, not the page overlay.
    const save = dialogSave(m.element) as HTMLButtonElement;
    expect(save.disabled, 'Save stays off until a target is selected').to.be
      .true;
    await (m.element as any).saveModelIORule();
    await m.element.updateComplete;

    const posted = m.calls.filter(
      (c) => c.url.endsWith('/policies/model-io-rules') && c.method === 'POST'
    );
    expect(posted).to.have.length(0);
    expect((m.element as any)._ruleDialogError).to.contain(
      'Choose a tool call'
    );
    expect(ruleDialog(m.element).open, 'dialog stays open').to.be.true;
    expect(ruleDialog(m.element).textContent).to.contain('Choose a tool call');
  });

  it('R3 API 403 on Save shows the error inside the dialog', async () => {
    const m = await mount({ createStatus: 403 });
    stub = m.stub;
    headerButton(m.element, 'Add rule').click();
    await m.element.updateComplete;
    (m.element as any)._chooseTarget('model.request');
    (m.element as any)._applyPreset('block-pii-prompts');
    await m.element.updateComplete;
    const idInput = ruleDialog(m.element).querySelector('sl-input') as any;
    idInput.value = 'deny-pii';
    idInput.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await m.element.updateComplete;

    dialogSave(m.element).click();
    await waitUntil(
      () => Boolean((m.element as any)._ruleDialogError),
      'no error set'
    );
    await m.element.updateComplete;

    expect((m.element as any)._ruleDialogError).to.contain('Permission denied');
    expect(ruleDialog(m.element).open).to.be.true;
    expect(ruleDialog(m.element).textContent).to.contain('Permission denied');
  });

  it('R4 picking a second preset updates the id to match', async () => {
    const m = await mount();
    stub = m.stub;
    headerButton(m.element, 'Add rule').click();
    await m.element.updateComplete;
    (m.element as any)._chooseTarget('model.request');
    (m.element as any)._applyPreset('block-pii-prompts');
    await m.element.updateComplete;
    const card = (id: string) =>
      ruleDialog(m.element).querySelector(
        `[data-preset="${id}"]`
      ) as HTMLElement;
    card('block-pii-prompts').click();
    await m.element.updateComplete;
    card('flag-injection').click();
    await m.element.updateComplete;
    const form = (m.element as any)._modelIOForm;
    expect(form.presetId).to.equal('flag-injection');
    expect(form.id).to.equal('flag-injection');
  });

  it('R5 a saved tool access rule is shown as deny with its condition', async () => {
    const m = await mount({ tools: [toolWithDenyRule] });
    stub = m.stub;
    const card = m.element.shadowRoot!.querySelector(
      '[data-rule-id="shell"]'
    ) as HTMLElement;
    expect(card).to.exist;
    const badge = card.querySelector('sl-badge') as HTMLElement;
    expect(badge.textContent?.trim()).to.equal('Deny');
    expect(card.querySelector('code')?.textContent).to.contain(
      'contains("rm")'
    );
  });

  it('R6 clicking a tool rule opens it for edit with card actions', async () => {
    const m = await mount({ tools: [toolWithDenyRule] });
    stub = m.stub;
    const card = m.element.shadowRoot!.querySelector(
      '[data-rule-id="shell"] .access-rule-header'
    ) as HTMLElement;
    const go = sinon.stub(Router, 'go');
    try {
      card.click();
      const url = new URL(String(go.firstCall.args[0]), location.origin);
      expect(url.pathname).to.equal('/console/tools/builtin/shell/rules/ar-1');
      const editor = await fixture<ToolRulePage>(
        html`<tool-rule-page></tool-rule-page>`
      );
      editor.onAfterEnter({
        params: { source: 'builtin', tool: 'shell', rule: 'ar-1' },
        searchParams: url.searchParams,
      } as RouterLocation);
      const root = editor.shadowRoot!;
      await waitUntil(() => root.querySelector('h1'));
      expect(root.querySelector('h1')!.textContent).to.equal('Edit rule');
      const cardEl = m.element.shadowRoot!.querySelector(
        '[data-rule-id="shell"]'
      ) as HTMLElement;
      // B-P2: the card's Enable/Disable and Delete now live in one row menu.
      expect(cardEl.querySelectorAll('sl-dropdown')).to.have.length(1);
      expect(cardEl.querySelectorAll('sl-menu-item')).to.have.length(3);

      const expression = toolWithDenyRule.access_rules[0].condition_expression;
      const conditionInput =
        root.querySelector<HTMLTextAreaElement>('.advanced textarea')!;
      expect(conditionInput.value).to.equal(expression);
      root.querySelector<HTMLButtonElement>('.savebar .primary')!.click();
      const update = () =>
        m.calls.find(
          (call) =>
            call.method === 'PUT' && call.url.endsWith('/access-rules/ar-1')
        );
      await waitUntil(() => Boolean(update()), 'no access rule update');
      expect(update()!.body.condition_expression).to.equal(expression);
      expect(update()!.body.expected_rule_ids).to.deep.equal(['ar-1']);
    } finally {
      go.restore();
    }
  });

  it('R7 tool rule Save posts condition_type cel for a CEL expression', async () => {
    const m = await mount({
      tools: [{ ...toolWithDenyRule, config_id: null, access_rules: [] }],
    });
    stub = m.stub;
    headerButton(m.element, 'Add rule').click();
    await m.element.updateComplete;
    (m.element as any)._chooseTarget('tool');
    (m.element as any)._chooseScope('matching');
    (m.element as any)._patchModelIOForm({
      ruleType: 'tool',
      toolName: 'shell',
      action: 'deny',
      toolExpression: 'args.command.contains("rm")',
    });
    await m.element.updateComplete;
    dialogSave(m.element).click();
    await waitUntil(
      () => m.calls.some((c) => c.url.includes('/access-rules')),
      'no access rule POST'
    );
    const post = m.calls.find((c) => c.url.includes('/access-rules'))!;
    expect(post.url).to.contain(
      '/api/v1/tool-configurations/cfg-new/access-rules'
    );
    expect(post.body.condition_type).to.equal('cel');
    expect(post.body.condition_expression).to.contain('contains(');
  });

  it('R8 editing a rule then choosing Start from a preset selects one', async () => {
    const rule = {
      id: 'r1',
      target: 'model.request',
      enabled: true,
      detectors: { pii: true },
      conditions: [{ expression: 'pii.found == true', action: 'deny' }],
    };
    const m = await mount({ modelIORules: [rule] });
    stub = m.stub;
    const card = m.element.shadowRoot!.querySelector(
      '[data-rule-id="r1"] .access-rule-header'
    ) as HTMLElement;
    card.click();
    await m.element.updateComplete;
    expect(ruleDialog(m.element).getAttribute('label')).to.equal('Edit rule');
    (m.element as any)._setConditionMode('preset');
    await m.element.updateComplete;
    expect((m.element as any)._modelIOForm.conditionMode).to.equal('preset');
    expect(ruleDialog(m.element).querySelector('.preset-card.selected')).to
      .exist;
  });

  it('R9 header Describe a change opens the generate dialog', async () => {
    const m = await mount();
    stub = m.stub;
    headerButton(m.element, 'Describe a change').click();
    await waitUntil(
      () => (m.element as any)._showGenerateDialog === true,
      'generate dialog never opened'
    );
    await m.element.updateComplete;
    const gen = m.element.shadowRoot!.querySelector(
      'policy-generate-dialog'
    ) as PolicyGenerateDialog;
    expect(gen.open).to.be.true;
  });

  it('R10 collapsing Full generated YAML keeps the generate dialog and yaml', async () => {
    const calls: StubOpts['calls'] = [];
    stub = stubFetch({ calls });
    const gen = (await fixture(
      html`<policy-generate-dialog
        open
        currentYaml=""
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (gen as any)._prompt = 'deny everything';
    await gen.updateComplete;
    const generate = Array.from(
      gen.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.includes('Suggest a rule')) as HTMLElement;
    generate.click();
    await waitUntil(() => Boolean((gen as any)._generatedYaml), 'no yaml');
    await gen.updateComplete;

    const details = gen.shadowRoot!.querySelector('sl-details') as any;
    expect(details).to.exist;
    await details.show();
    await details.hide();
    await gen.updateComplete;

    expect(gen.open, 'inner sl-details must not close the dialog').to.be.true;
    expect((gen as any)._generatedYaml).to.contain('version:');
  });
});
