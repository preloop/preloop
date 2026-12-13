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
      '/console/rule-editor?from_approval=sample%2Fcall'
    );
  });

  it('drafts an expired native hook call against its recorded tool configuration', () => {
    const hook = {
      id: 'shell-call',
      tool_name: 'Bash',
      tool_configuration_id: 'native-config',
      status: 'expired',
      rule_context: { source: 'agent_permission_hook' },
      tool_args: { command: 'pwd', _preloop_tool_origin: 'native' },
    } as unknown as ApprovalRequest;
    expect(approvalRuleHref(hook)).to.equal(
      '/console/rule-editor?from_approval=shell-call'
    );
    expect(approvalRuleHref({ ...hook, tool_configuration_id: null })).to.equal(
      null
    );
    expect(
      approvalRuleHref({ ...hook, tool_args: { command: '[REDACTED:secret]' } })
    ).to.equal(null);
    expect(
      approvalRuleHref({ ...hook, tool_name: 'mcp__server__tool' })
    ).to.equal(null);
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
