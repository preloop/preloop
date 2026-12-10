import { expect } from '@open-wc/testing';
import { approvalRuleHref } from './approval-question';
import type { ApprovalRequest } from '../types';

describe('approval rule drafts', () => {
  it('links an ordinary tool call using only its encoded request id', () => {
    const request = {
      id: 'sample/call',
      tool_args: { amount: 5 },
    } as unknown as ApprovalRequest;
    expect(approvalRuleHref(request)).to.equal(
      '/console/policies?from_approval=sample%2Fcall'
    );
  });

  it('excludes rewritten and reference-only arguments, including older records', () => {
    for (const payload of [
      { tool_args: { limit: 5 }, rule_context: { tool_args_redacted: true } },
      { tool_args: { nested: [{ text: 'recipient [REDACTED:email]' }] } },
      { tool_args: {}, rule_context: { source: 'rule_evaluation_error' } },
      { is_question: true, tool_args: {} },
      { tool_args: null },
      { tool_args: { _preloop_sealed_args: 'fixture' } },
      { tool_args: { _preloop_policy_held_args: true } },
      { tool_args: {}, rule_context: { reference_only: true } },
      { tool_args: {}, rule_context: { has_held_content: true } },
      ...[
        'subject_scoped_rule',
        'agent_permission_hook',
        'model_io_rule',
        'sensitive_data_rule',
      ].map((source) => ({ tool_args: {}, rule_context: { source } })),
      { tool_args: { _preloop_reference: true } },
    ]) {
      expect(
        approvalRuleHref({
          id: 'call',
          ...payload,
        } as unknown as ApprovalRequest)
      ).to.equal(null);
    }
  });
});
