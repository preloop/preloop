import type { SubjectGovernanceConfig } from '../types';
import {
  normalizeScopedToolRules,
  serializeScopedToolRules,
} from './scoped-governance';

/** What GET and PUT of an agent's or a flow's settings answer. */
export interface GovernanceState {
  config: SubjectGovernanceConfig;
  revision?: string | null;
}

/** The server refused a save because somebody else saved first. */
export class GovernanceStaleError extends Error {
  constructor() {
    super('Somebody else changed these settings.');
    this.name = 'GovernanceStaleError';
  }
}

/** Both people changed the same thing. `current` is what is stored now. */
export class GovernanceConflictError extends Error {
  constructor(
    readonly parts: string[],
    readonly current: GovernanceState
  ) {
    super(
      `Your change was not saved. Somebody else just changed ${parts.join(
        ' and '
      )}. You see their version now. Make your change again if you still want it.`
    );
    this.name = 'GovernanceConflictError';
  }
}

/** Compare by content: neither key order nor absent keys are a change. */
function same(left: unknown, right: unknown): boolean {
  const plain = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(plain);
    if (value && typeof value === 'object')
      return Object.fromEntries(
        Object.entries(value as Record<string, unknown>)
          .filter(([, inner]) => inner !== undefined && inner !== null)
          .sort(([a], [b]) => (a < b ? -1 : 1))
          .map(([key, inner]) => [key, plain(inner)])
      );
    return value ?? null;
  };
  return JSON.stringify(plain(left)) === JSON.stringify(plain(right));
}

type Named = Record<string, unknown>;

/**
 * Apply what one person changed (base to mine) to what is stored now.
 *
 * Changes to different settings, tools, budgets or models are both kept. A
 * part that both changed differently is reported and theirs is left alone.
 */
export function mergeGovernance(
  base: SubjectGovernanceConfig,
  mine: SubjectGovernanceConfig,
  theirs: SubjectGovernanceConfig
): { config: SubjectGovernanceConfig; conflicts: string[] } {
  const conflicts: string[] = [];
  const pick = <T>(b: T, m: T, t: T, label: string): T => {
    if (same(b, m) || same(m, t)) return t;
    if (same(b, t)) return m;
    conflicts.push(label);
    return t;
  };
  const byName = <T>(
    b: Named | undefined,
    m: Named | undefined,
    t: Named | undefined,
    label: (name: string) => string
  ): Record<string, T> => {
    const result: Named = {};
    for (const name of new Set([
      ...Object.keys(t ?? {}),
      ...Object.keys(m ?? {}),
    ])) {
      const value = pick(b?.[name], m?.[name], t?.[name], label(name));
      if (value !== undefined) result[name] = value;
    }
    return result as Record<string, T>;
  };
  const rules = (config: SubjectGovernanceConfig) =>
    serializeScopedToolRules(normalizeScopedToolRules(config.tool_rules));

  const config: SubjectGovernanceConfig = {
    ...theirs,
    allowed_models: mergeModels(
      base.allowed_models ?? [],
      mine.allowed_models ?? [],
      theirs.allowed_models ?? [],
      () => conflicts.push('the allowed models')
    ),
    // Lifting a block and adding one are independent, model by model.
    denied_models: combineModels(
      base.denied_models ?? [],
      mine.denied_models ?? [],
      theirs.denied_models ?? []
    ),
    follow_new_releases: pick(
      base.follow_new_releases ?? null,
      mine.follow_new_releases ?? null,
      theirs.follow_new_releases ?? null,
      'whether newer releases are allowed'
    ),
    model_budgets: byName(
      base.model_budgets,
      mine.model_budgets,
      theirs.model_budgets,
      (name) => `the budget of ${name}`
    ),
    tool_rules: byName(
      rules(base),
      rules(mine),
      rules(theirs),
      (name) => `the rules of ${name}`
    ),
    tool_enabled_overrides: byName(
      base.tool_enabled_overrides,
      mine.tool_enabled_overrides,
      theirs.tool_enabled_overrides,
      (name) => `whether ${name} is on`
    ),
    approval_workflow_id: pick(
      base.approval_workflow_id ?? null,
      mine.approval_workflow_id ?? null,
      theirs.approval_workflow_id ?? null,
      'the approval route'
    ),
    native_tool_approvals: pick(
      base.native_tool_approvals ?? null,
      mine.native_tool_approvals ?? null,
      theirs.native_tool_approvals ?? null,
      'the approval setting'
    ),
    claude_code_prompts: pick(
      base.claude_code_prompts ?? null,
      mine.claude_code_prompts ?? null,
      theirs.claude_code_prompts ?? null,
      'who answers Claude Code’s own prompts'
    ),
  };
  return { config, conflicts };
}

/** Keep both people's additions and removals. */
function combineModels(
  base: string[],
  mine: string[],
  theirs: string[]
): string[] {
  return [
    ...theirs.filter((name) => !base.includes(name) || mine.includes(name)),
    ...mine.filter((name) => !base.includes(name) && !theirs.includes(name)),
  ];
}

/**
 * Keep one person's additions and the other's removals.
 *
 * An empty list allows every model, so a list that became empty or stopped
 * being empty is a decision, never something to combine by itself.
 */
function mergeModels(
  base: string[],
  mine: string[],
  theirs: string[],
  conflict: () => void
): string[] {
  const set = (list: string[]) => [...new Set(list)].sort();
  if (same(set(base), set(mine)) || same(set(mine), set(theirs))) return theirs;
  if (same(set(base), set(theirs))) return mine;
  const merged = combineModels(base, mine, theirs);
  if (!base.length || !mine.length || !theirs.length || !merged.length) {
    conflict();
    return theirs;
  }
  return merged;
}

/**
 * Save one change without undoing anybody else's.
 *
 * @returns what is stored now and whether somebody else's change was kept
 *   beside this one.
 * @throws GovernanceConflictError when both changed the same part. Nothing of
 *   this change was saved.
 */
export async function saveGovernanceChange<T extends GovernanceState>(options: {
  base: GovernanceState;
  mine: SubjectGovernanceConfig;
  read: () => Promise<T>;
  write: (
    config: SubjectGovernanceConfig,
    revision?: string | null
  ) => Promise<T>;
}): Promise<{ saved: T; combined: boolean }> {
  let config = options.mine;
  let revision = options.base.revision;
  let combined = false;
  for (let attempt = 0; ; attempt++) {
    try {
      return { saved: await options.write(config, revision), combined };
    } catch (error) {
      if (!(error instanceof GovernanceStaleError) || attempt >= 3) throw error;
      const current = await options.read();
      const merged = mergeGovernance(
        options.base.config,
        options.mine,
        current.config
      );
      if (merged.conflicts.length)
        throw new GovernanceConflictError(merged.conflicts, current);
      config = merged.config;
      revision = current.revision;
      combined = true;
    }
  }
}

export const COMBINED_NOTICE =
  'Saved. Somebody else changed these settings at the same time. Both changes are kept.';
