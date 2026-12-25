import { expect } from '@open-wc/testing';
import {
  GovernanceConflictError,
  GovernanceStaleError,
  mergeGovernance,
  saveGovernanceChange,
} from './governance-change';
import type { SubjectGovernanceConfig } from '../types';

const config = (
  change: Partial<SubjectGovernanceConfig> = {}
): SubjectGovernanceConfig => ({
  allowed_models: ['a', 'b'],
  model_budgets: {},
  tool_rules: {},
  tool_enabled_overrides: {},
  approval_workflow_id: null,
  native_tool_approvals: null,
  ...change,
});
const rule = (action: string) => ({ id: 'r', action });

describe('Two people changing the same agent', () => {
  it('never allows a removed model again', () => {
    const merged = mergeGovernance(
      config(),
      config({ native_tool_approvals: 'off' }),
      config({ allowed_models: ['a'] })
    );
    expect(merged.conflicts).to.deep.equal([]);
    expect(merged.config.allowed_models).to.deep.equal(['a']);
    expect(merged.config.native_tool_approvals).to.equal('off');
  });
  it('saves the choice for Claude Code’s own prompts beside another change', () => {
    const kept = mergeGovernance(
      config(),
      config({ claude_code_prompts: 'terminal' }),
      config({ allowed_models: ['a'] })
    );
    expect(kept.conflicts).to.deep.equal([]);
    expect(kept.config.claude_code_prompts).to.equal('terminal');
    expect(kept.config.allowed_models).to.deep.equal(['a']);
    const both = mergeGovernance(
      config(),
      config({ claude_code_prompts: 'terminal' }),
      config({ claude_code_prompts: 'ask' })
    );
    expect(both.conflicts).to.have.length(1);
    expect(both.config.claude_code_prompts).to.equal('ask');
  });
  it('keeps blocked models and the newer releases switch beside other changes', () => {
    const { config: merged, conflicts } = mergeGovernance(
      config({ denied_models: ['old'] }),
      config({ denied_models: ['old', 'mine'], native_tool_approvals: 'off' }),
      config({ denied_models: ['theirs'], follow_new_releases: false })
    );
    expect(conflicts).to.deep.equal([]);
    expect(merged.denied_models).to.deep.equal(['theirs', 'mine']);
    expect(merged.follow_new_releases).to.equal(false);
    expect(merged.native_tool_approvals).to.equal('off');
    const switched = mergeGovernance(
      config(),
      config({ follow_new_releases: false }),
      config({ allowed_models: ['a'] })
    );
    expect(switched.config.follow_new_releases).to.equal(false);
    const both = mergeGovernance(
      config({ follow_new_releases: null }),
      config({ follow_new_releases: true }),
      config({ follow_new_releases: false })
    );
    expect(both.conflicts).to.have.length(1);
    expect(both.config.follow_new_releases).to.equal(false);
  });
  it('keeps one person’s added model and the other’s removal', () => {
    const { config: merged, conflicts } = mergeGovernance(
      config(),
      config({ allowed_models: ['a', 'b', 'c'] }),
      config({ allowed_models: ['a'] })
    );
    expect(conflicts).to.deep.equal([]);
    expect(merged.allowed_models).to.deep.equal(['a', 'c']);
  });
  it('asks when a combination would allow every model', () => {
    for (const [mine, theirs] of [
      [['a'], ['b']],
      [[], ['a']],
      [['a', 'b', 'c'], []],
    ]) {
      const merged = mergeGovernance(
        config(),
        config({ allowed_models: mine }),
        config({ allowed_models: theirs })
      );
      expect(merged.conflicts).to.deep.equal(['the allowed models']);
      expect(merged.config.allowed_models).to.deep.equal(theirs);
    }
  });
  it('keeps rules of different tools and reports the same tool', () => {
    const kept = mergeGovernance(
      config({ tool_rules: { x: [rule('allow')] } }),
      config({ tool_rules: { x: [rule('allow')], y: [rule('deny')] } }),
      config({ tool_rules: {}, tool_enabled_overrides: { z: false } })
    );
    expect(kept.conflicts).to.deep.equal([]);
    expect(Object.keys(kept.config.tool_rules)).to.deep.equal(['y']);
    expect(kept.config.tool_enabled_overrides).to.deep.equal({ z: false });
    const clash = mergeGovernance(
      config({ tool_rules: { x: [rule('allow')] } }),
      config({ tool_rules: { x: [rule('require_approval')] } }),
      config({ tool_rules: { x: [rule('deny')] } })
    );
    expect(clash.conflicts).to.deep.equal(['the rules of x']);
    expect(clash.config.tool_rules.x[0].action).to.equal('deny');
  });
  it('saves the combined settings, or nothing when both changed one thing', async () => {
    const stored = {
      config: config({ allowed_models: ['a'] }),
      revision: 'two',
    };
    const sent: Array<[SubjectGovernanceConfig, unknown]> = [];
    const run = (mine: SubjectGovernanceConfig) =>
      saveGovernanceChange({
        base: { config: config(), revision: 'one' },
        mine,
        read: async () => stored,
        write: async (next, revision) => {
          if (revision !== stored.revision) throw new GovernanceStaleError();
          sent.push([next, revision]);
          return { config: next, revision: 'three' };
        },
      });
    const { saved, combined } = await run(
      config({ native_tool_approvals: 'off' })
    );
    expect(combined).to.equal(true);
    expect(saved.config.allowed_models).to.deep.equal(['a']);
    expect(sent).to.have.length(1);
    let failure: unknown;
    await run(config({ allowed_models: ['b'] })).catch((e) => (failure = e));
    expect(failure).to.be.instanceOf(GovernanceConflictError);
    expect((failure as Error).message).to.contain('the allowed models');
    expect(sent).to.have.length(1);
  });
});
