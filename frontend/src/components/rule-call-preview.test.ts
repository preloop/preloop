import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './rule-call-preview';
import type { RuleCallPreview } from './rule-call-preview';

describe('Call replay', () => {
  it('checks a draft at its approval anchor and groups results without linking an approval as an audit event', async () => {
    localStorage.setItem('accessToken', 'test');
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          decision: 'deny',
          matched_rule: 'draft-1',
          checked_rules: [],
        })
      )
    );
    try {
      const element = await fixture<RuleCallPreview>(
        html`<rule-call-preview
          grouped
          toolName="refund"
          server="Payments"
          source="mcp"
          configId="config"
          beforeId="anchor"
          .draft=${{ action: 'deny', is_enabled: true, condition_expression: null, condition_type: 'auto' }}
          .calls=${[{ arguments: { amount: 50 }, event_id: 'approval' }]}
        ></rule-call-preview>`
      );
      const root = element.shadowRoot!;
      await waitUntil(() => root.textContent!.includes('1 of 1'));
      expect(JSON.parse(String(fetch.firstCall.args[1]!.body))).to.include({
        tool_configuration_id: 'config',
        draft_before_rule_id: 'anchor',
        draft_with_stored_rules: true,
      });
      root.querySelector('button')!.click();
      await element.updateComplete;
      expect(root.querySelector('.calls')!.hasAttribute('hidden')).to.equal(
        false
      );
      expect(root.querySelector('a')).to.be.null;
    } finally {
      fetch.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
