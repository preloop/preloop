import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import type { RouterLocation } from '../../router';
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
  beforeEach(() => {
    invalidateApiCaches();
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
        return new Response(JSON.stringify(data[path] || []));
      });
  });
  afterEach(() => {
    fetch.restore();
    localStorage.clear();
    sessionStorage.clear();
    invalidateApiCaches();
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
      .and.include('x'.repeat(3000))
      .and.include('{"region":"east"}')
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
});
