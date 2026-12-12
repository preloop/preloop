import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { ToolWithRules } from './tools-editor-component';
import { ToolRuleLadder } from './tool-rule-ladder';
import { conditionWords } from '../utils/ladder-rule';
import './tool-rule-ladder';

const tool: ToolWithRules = {
  name: 'refund',
  source: 'mcp',
  source_id: 'server-1',
  source_name: 'Payments',
  config_id: 'cfg-1',
  description: 'Refund an amount in cents',
  schema: { properties: { amount: { type: 'integer' } } },
  is_enabled: true,
  approval_workflow_id: null,
  has_approval_condition: false,
  access_rules: [
    {
      id: 'approval-1',
      action: 'require_approval',
      condition_expression: 'args.amount > 5000',
      priority: 1,
      condition_type: 'cel',
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    },
  ],
};

describe('tool-rule-ladder', () => {
  let fetchStub: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (url: RequestInfo | URL) =>
      Response.json(
        String(url).includes('recent-calls')
          ? []
          : {
              decision: 'allow',
              matched_rule: 'draft-1',
              checked_rules: [],
              also_matched_rule_ids: [],
            }
      )
    );
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  it('previews and saves the original approval arguments at the reviewed position', async () => {
    const args = {
      memo: 'm'.repeat(3000),
      invoice: { region: 'east', lines: [{ id: 2 }] },
      'field.with.dots': 'example',
    };
    const approval = {
      toolKey: 'refund',
      arguments: args,
      workflow: '',
      beforeId: 'approval-1',
      beforeAction: 'require_approval',
    };
    const el = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder
        .tool=${tool}
        .approval=${approval}
        mcpDefault="allow"
      ></tool-rule-ladder>`
    );
    const root = el.shadowRoot!;
    expect(
      root.querySelector('li:first-child')?.classList.contains('ghost')
    ).to.equal(true);
    expect(root.querySelector('.compact-data')?.textContent).to.contain(
      '3000 characters'
    );
    expect(root.querySelector('.compact-data')?.textContent).not.to.contain(
      args.memo
    );
    await waitUntil(
      () => !!root.querySelector('.draft.caught'),
      'matching preview did not highlight the proposal'
    );
    const req = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/policies/evaluate'))!;
    const body = JSON.parse(req.args[1].body);
    expect(body.args).to.deep.equal(args);
    expect(body.draft_before_rule_id).to.equal('approval-1');
    const saved = sinon.spy();
    el.addEventListener('save-rule', (e) => {
      const detail = (e as CustomEvent).detail;
      saved(detail);
      detail.resolve();
    });
    root.querySelector<HTMLButtonElement>('.primary')!.click();
    await waitUntil(() => saved.called);
    const detail = saved.firstCall.args[0];
    expect(detail.beforeId).to.equal('approval-1');
    expect(detail.formData.condition_expression).to.equal(
      body.draft_rule.condition_expression
    );
    expect(detail.formData.condition_expression).to.contain(
      JSON.stringify(args.memo)
    );
    expect(detail.formData.condition_expression).to.contain(
      JSON.stringify(args.invoice)
    );
    expect(detail.formData.condition_expression).to.contain(
      'args["field.with.dots"]'
    );
  });

  it('names the inherited fallback and keeps the order while cancelling an edit', async () => {
    const el = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder
        .tool=${tool}
        .mcpDefault=${'deny'}
      ></tool-rule-ladder>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('.fallback')?.textContent).to.contain(
      'Account default'
    );
    expect(root.querySelector('.fallback strong')?.textContent).to.equal(
      'Deny'
    );
    root.querySelector<HTMLButtonElement>('.add')!.click();
    await el.updateComplete;
    expect(
      root.querySelector('li:nth-child(2)')?.classList.contains('draft')
    ).to.equal(true);
    root
      .querySelector('select')!
      .dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
      );
    await el.updateComplete;
    expect(root.querySelector('.draft')).to.equal(null);
    expect(
      root.querySelector('li:first-child')?.getAttribute('data-rule')
    ).to.equal('approval-1');
  });

  it('accepts and discards generated rungs separately', async () => {
    const proposals = [
      { action: 'deny', expression: 'args.amount > 25000', new: true },
      {
        action: 'require_approval',
        expression: 'args.amount > 10000',
        new: true,
      },
    ];
    fetchStub.withArgs('/api/v1/policies/generate').resolves(
      Response.json({
        changes: [
          { server: tool.source_name, tool: tool.name, rules: proposals },
        ],
        checks: [{ label: 'Large refund', outcome_text: 'Denied' }],
      })
    );
    const el = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder .tool=${tool}></tool-rule-ladder>`
    );
    const root = el.shadowRoot!;
    const input = root.querySelector<HTMLInputElement>('#words')!;
    input.value = 'Deny very large refunds and hold large ones.';
    input.dispatchEvent(new Event('input'));
    await el.updateComplete;
    root.querySelector<HTMLButtonElement>('.words button')!.click();
    await waitUntil(() => root.querySelectorAll('.ghost').length === 2);
    expect(root.querySelector('.draft')!.textContent).to.contain(
      'Large refund'
    );
    const saved = sinon.spy();
    el.addEventListener('save-rule', (e) => {
      const detail = (e as CustomEvent).detail;
      saved(detail.formData);
      detail.resolve();
    });
    root.querySelector<HTMLButtonElement>('.primary')!.click();
    await waitUntil(() => root.querySelectorAll('.ghost').length === 1);
    expect(saved.firstCall.args[0].condition_expression).to.equal(
      proposals[0].expression
    );
    expect(root.querySelector('.condition code')!.textContent).to.equal(
      proposals[1].expression
    );
    root.querySelector<HTMLButtonElement>('.draft-actions .quiet')!.click();
    await el.updateComplete;
    expect(root.querySelector('.ghost')).to.equal(null);
    expect(saved.calledOnce).to.equal(true);
  });

  it('preserves an existing compound expression when only its decision changes', async () => {
    const original = 'args.amount  >  5000 && args.amount <= 10000';
    const current = {
      ...tool,
      access_rules: [
        { ...tool.access_rules![0], condition_expression: original },
      ],
    };
    const el = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder .tool=${current}></tool-rule-ladder>`
    );
    const root = el.shadowRoot!;
    root
      .querySelector<HTMLButtonElement>('[aria-label="Edit rule 1"]')!
      .click();
    await el.updateComplete;
    expect(
      root.querySelectorAll('select[aria-label="Operator"]')
    ).to.have.length(2);
    const select = root.querySelector<HTMLSelectElement>(
      '[aria-label="Decision"]'
    )!;
    select.value = 'deny';
    select.dispatchEvent(new Event('change'));
    const saved = sinon.spy();
    el.addEventListener('save-rule', (e) => {
      const detail = (e as CustomEvent).detail;
      saved(detail.formData);
      detail.resolve();
    });
    root.querySelector<HTMLButtonElement>('.primary')!.click();
    expect(saved.firstCall.args[0]).to.include({
      action: 'deny',
      condition_expression: original,
    });
  });

  it('keeps owner-managed tools read-only', async () => {
    const el = await fixture<ToolRuleLadder>(
      html`<tool-rule-ladder
        .tool=${tool}
        .readOnly=${true}
        .mcpDefault=${'allow'}
      ></tool-rule-ladder>`
    );
    expect(el.shadowRoot!.querySelector('button,.words')).to.equal(null);
    expect(el.shadowRoot!.querySelector('.fallback')?.textContent).to.contain(
      'Shared server policy'
    );
  });

  it('preserves imported expressions with CEL-only escapes', () => {
    const expression = String.raw`args.path.contains("\x2f")`;
    expect(conditionWords(expression)).to.equal('If ' + expression);
  });
});
