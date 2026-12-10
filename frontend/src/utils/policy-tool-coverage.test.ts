import { expect } from '@open-wc/testing';
import type { AccessRule, ToolRuleIndexRow } from '../api';
import { serverCoverage } from './policy-tool-coverage';

describe('serverCoverage', () => {
  const tool: ToolRuleIndexRow = {
    name: 'update_record',
    source: 'mcp',
    source_id: 'source-1',
    source_name: 'Records',
    is_enabled: true,
    approval_workflow_id: null,
    config_id: null,
    has_approval_condition: false,
    access_rules: [],
  };
  const approve: AccessRule = {
    id: 'approval-rule',
    account_id: 'account',
    tool_configuration_id: 'config',
    action: 'require_approval',
    condition_expression: null,
    condition_type: 'cel',
    priority: 1,
    description: null,
    is_enabled: true,
    approval_workflow_id: null,
  };

  it('counts tools once, respecting precedence, availability, legacy workflows and saved defaults', () => {
    const deny: AccessRule = { ...approve, action: 'deny', priority: 0 };
    const tools = [
      { ...tool, access_rules: [deny, approve] },
      {
        ...tool,
        access_rules: [
          { ...deny, condition_expression: 'args.value > 3' },
          approve,
        ],
      },
      { ...tool, access_rules: [{ ...deny, is_enabled: false }, approve] },
      { ...tool, approval_workflow_id: 'workflow' },
      { ...tool, is_enabled: false, access_rules: [approve] },
      { ...tool, missing_tool: true, access_rules: [approve] },
      { ...tool, shadowed: true },
      tool,
      { ...tool, source_id: 'source-2' },
    ];
    const groups = serverCoverage(tools, 'allow');
    expect(groups.size).to.equal(2);
    expect(groups.get('source-1')?.total).to.equal(7);
    expect(groups.get('source-1')?.counts).to.deep.equal({
      require_approval: 2,
      allow: 1,
      deny: 1,
      conditional: 1,
      disabled: 1,
      unavailable: 1,
      default: 0,
    });
    expect(groups.get('source-2')?.counts.allow).to.equal(1);
    expect(
      serverCoverage([tool], 'default').get('source-1')?.counts.default
    ).to.equal(1);
  });
  it('handles boolean literals in the simple and CEL evaluators', () => {
    const simpleTrue: AccessRule = {
      ...approve,
      condition_expression: ' TRUE ',
      condition_type: 'simple',
    };
    const tools = [
      { ...tool, access_rules: [simpleTrue] },
      { ...tool, access_rules: [{ ...approve, condition_expression: 'true' }] },
      { ...tool, access_rules: [{ ...approve, condition_expression: 'TRUE' }] },
      {
        ...tool,
        approval_workflow_id: 'workflow',
        access_rules: [{ ...simpleTrue, condition_expression: 'fALsE' }],
      },
      {
        ...tool,
        access_rules: [
          { ...approve, condition_expression: 'false' },
          simpleTrue,
        ],
      },
    ];
    const counts = serverCoverage(tools, 'deny').get('source-1')!.counts;
    expect(counts.require_approval).to.equal(3);
    expect(counts.conditional).to.equal(1);
    expect(counts.deny).to.equal(1);
  });
});
