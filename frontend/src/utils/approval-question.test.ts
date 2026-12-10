import { expect } from '@open-wc/testing';
import { approvalRuleHref } from './approval-question';
import type { ApprovalRequest } from '../types';

describe('approval rule drafts', () => {
  it('excludes rewritten and reference-only arguments, including older records', () => {
    for (const payload of [
      { tool_args: { limit: 5 }, rule_context: { tool_args_redacted: true } },
      { tool_args: { nested: [{ text: 'recipient [REDACTED:email]' }] } },
      { tool_args: { _preloop_reference: true } },
    ]) {
      expect(
        approvalRuleHref({ id: 'call', ...payload } as ApprovalRequest)
      ).to.equal(null);
    }
  });
});
