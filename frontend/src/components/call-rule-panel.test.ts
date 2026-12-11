import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { type CallRulePanel } from './call-rule-panel';
import './call-rule-panel';

describe('call-first rule panel', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'example'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('uses the verified approval once and excludes redacted history', async () => {
    sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json([
          { arguments: { nested: { b: 2, a: 1 }, mode: 'read' } },
          { arguments: { mode: '***REDACTED***' } },
          { arguments: { mode: 'write' } },
        ])
      );
    const el = await fixture<CallRulePanel>(
      html`<call-rule-panel
        toolName="update_record"
        .approvalCall=${{ mode: 'read', nested: { a: 1, b: 2 } }}
      ></call-rule-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('.call').length === 2);
    const picks = root.querySelectorAll<HTMLInputElement>('.pick input');
    expect(picks[0].checked).to.be.true;
    expect(picks[1].checked).to.be.false;
    expect(root.querySelector('.source')?.textContent).to.contain('Approval');
    expect(root.querySelector('.sentence')?.textContent).to.contain(
      'mode is read'
    );
  });

  it('uses schema examples for ambiguous names and checks the chosen action before save', async () => {
    const evaluations: {
      args: Record<string, unknown>;
      draft_rule: { action: string };
    }[] = [];
    const request = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      expect(String(url)).to.include('/policies/evaluate');
      const body = JSON.parse(String(init?.body));
      evaluations.push(body);
      return Response.json({
        decision: 'deny',
        matched_rule: 'draft-1',
        checked_rules: [],
        also_matched_rule_ids: [],
      });
    });
    const el = await fixture<CallRulePanel>(
      html`<call-rule-panel
        toolName="lookup"
        ambiguousHistory
        .toolSchema=${{ properties: { category: { enum: ['public', 'archived'] } } }}
      ></call-rule-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('.call').length === 2);
    expect(root.textContent).to.include('Schema examples');
    expect(request.called).to.be.false;
    const advance = () =>
      root.querySelector<HTMLButtonElement>('.primary')!.click();
    root.querySelector<HTMLInputElement>('.all input')!.click();
    await el.updateComplete;
    advance();
    await el.updateComplete;
    root.querySelectorAll<HTMLInputElement>('.card input')[2].click();
    await el.updateComplete;
    advance();
    await waitUntil(() => root.querySelectorAll('.outcome.deny').length === 2);
    expect(evaluations.map((e) => e.args)).to.deep.equal([
      { category: 'public' },
      { category: 'archived' },
    ]);
    expect(evaluations.map((e) => e.draft_rule.action)).to.deep.equal([
      'deny',
      'deny',
    ]);
    const save = new Promise<CustomEvent>((resolve) =>
      el.addEventListener('save-rule', (e) => resolve(e as CustomEvent), {
        once: true,
      })
    );
    advance();
    const event = await save;
    expect(event.detail.formData).to.include({
      action: 'deny',
      condition_expression: null,
      approval_workflow_id: null,
    });
    event.detail.resolve();
  });
});
