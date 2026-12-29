import { expect } from '@open-wc/testing';
import {
  approvalRuleAction,
  approvalQuestion,
  approvalRuleHref,
  approvalTarget,
  classifierTiming,
} from './approval-question';
import type { ApprovalRequest } from '../types';

describe('approval rule drafts', () => {
  it('names the signed-in member when no agent was recorded', () => {
    const request = {
      requester_name: 'Jane Doe',
      tool_name: 'lookup',
      tool_args: {},
    } as ApprovalRequest;
    expect(approvalQuestion(request)).to.equal(
      'Jane Doe wants to run lookup. Allow it?'
    );
  });
  it('links an ordinary tool call using only its encoded request id', () => {
    const request = {
      id: 'sample/call',
      tool_args: { amount: 5 },
    } as unknown as ApprovalRequest;
    expect(approvalRuleHref(request)).to.equal(
      '/console/rule-editor?from_approval=sample%2Fcall'
    );
    expect(approvalRuleHref(request, 'none')).to.equal(
      '/console/rule-editor?from_approval=sample%2Fcall&select_arguments=none'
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

  it('never drafts a rule from a call that an approver changed', () => {
    const request = {
      id: 'request-1',
      tool_name: 'create_refund',
      tool_args: { amount: 80 },
      argument_changes: [
        {
          name: 'amount',
          before: 120,
          after: 80,
          added: false,
          removed: false,
        },
      ],
    } as unknown as ApprovalRequest;
    expect(approvalRuleHref(request)).to.equal(null);
    expect(approvalRuleHref({ ...request, argument_changes: [] })).to.contain(
      'from_approval=request-1'
    );
  });

  it('explains why owner consent cannot seed a tool rule', () => {
    const consent = {
      tool_name: 'owner_consent',
      tool_args: {},
    } as ApprovalRequest;
    expect(approvalRuleHref(consent)).to.equal(null);
    expect(approvalRuleAction(consent)?.reason).to.include('Owner consent');
  });

  it('offers neither a draft nor a rule prompt for a question', () => {
    const question = { is_question: true, tool_args: {} } as ApprovalRequest;
    expect(approvalRuleHref(question)).to.equal(null);
    expect(approvalRuleAction(question)).to.equal(null);
  });

  it('excludes rewritten and reference-only arguments, including older records', () => {
    for (const payload of [
      { tool_args: { limit: 5 }, rule_context: { tool_args_redacted: true } },
      { tool_args: { nested: [{ text: 'recipient [REDACTED:email]' }] } },
      { tool_args: {}, rule_context: { source: 'rule_evaluation_error' } },
      { tool_args: { value: '***REDACTED***' } },
      { tool_args: null },
      { tool_args: { _preloop_sealed_args: 'fixture' } },
      { tool_args: { _preloop_policy_held_args: true } },
      { tool_args: {}, rule_context: { reference_only: true } },
      { tool_args: {}, rule_context: { has_held_content: true } },
      ...[
        'subject_scoped_rule',
        'registry',
        'future_source',
        'agent_permission_hook',
        'model_io_rule',
        'sensitive_data_rule',
      ].map((source) => ({ tool_args: {}, rule_context: { source } })),
      { tool_args: { _preloop_reference: true } },
    ]) {
      const request = { id: 'call', ...payload } as unknown as ApprovalRequest;
      expect(approvalRuleHref(request)).to.equal(null);
      expect(approvalRuleAction(request)?.reason).to.be.a('string').and.not
        .empty;
    }
  });
});

describe('approvalTarget', () => {
  const held = (args: object, context: object) =>
    approvalTarget({
      tool_args: args,
      rule_context: { source: 'sensitive_data_rule', ...context },
    } as unknown as ApprovalRequest);

  it("takes the server's word over an argument the agent named target", () => {
    expect(held({ target: 'tool.result' }, { target: 'tool.args' })).to.equal(
      'tool.args'
    );
    expect(held({}, { target: 'tool.result' })).to.equal('tool.result');
  });

  it('still reads a record that predates the server field', () => {
    expect(held({ target: 'tool.result' }, {})).to.equal('tool.result');
  });
});

describe('classifier timing', () => {
  const held = (summary: Record<string, unknown>) =>
    ({
      id: 'held',
      tool_args: {},
      rule_context: { source: 'model_io_rule', detector_summary: summary },
    }) as unknown as ApprovalRequest;

  it('shows verdict latency and cache state from the detector summary', () => {
    expect(
      classifierTiming(
        held({
          'classifier.name': 'program_secrets',
          'classifier.latency_ms': 41.6,
          'classifier.cache_hit': true,
        })
      )
    ).to.equal('program_secrets verdict in 42 ms (cached)');
    expect(
      classifierTiming(
        held({ 'classifier.latency_ms': 9, 'classifier.cache_hit': false })
      )
    ).to.equal('classifier verdict in 9 ms (fresh)');
  });

  it('is absent when no classifier ran', () => {
    expect(classifierTiming(held({ 'pii.found': true }))).to.equal(null);
  });
});
