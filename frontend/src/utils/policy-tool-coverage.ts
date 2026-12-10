import type { AccessRule, ToolRuleIndexRow } from '../api';

export type ToolCoverage =
  AccessRule['action'] | 'conditional' | 'disabled' | 'unavailable' | 'default';

export interface ServerCoverage {
  id: string;
  name: string;
  total: number;
  counts: Record<ToolCoverage, number>;
}

function toolSetting(
  tool: ToolRuleIndexRow,
  fallback: ToolCoverage
): ToolCoverage {
  if (tool.shadowed) return 'unavailable';
  if (!tool.is_enabled) return 'disabled';
  const rules = (tool.access_rules || []).filter((rule) => rule.is_enabled);
  if (!rules.length)
    return tool.approval_workflow_id ? 'require_approval' : fallback;
  // The rules index returns rules in evaluation order (lowest priority first).
  for (const rule of rules) {
    if (!rule.condition_expression) return rule.action;
    const expression = rule.condition_expression.trim();
    const literal =
      rule.condition_type === 'simple' ? expression.toLowerCase() : expression;
    if (literal === 'false') continue;
    return literal === 'true' ? rule.action : 'conditional';
  }
  return fallback;
}

/** Account-wide tool settings. Per-agent rules can override these settings. */
export function serverCoverage(
  tools: ToolRuleIndexRow[],
  fallback: ToolCoverage
): Map<string, ServerCoverage> {
  const groups = new Map<string, ServerCoverage>();
  for (const tool of tools) {
    if (tool.source !== 'mcp' || !tool.source_id || tool.missing_tool) continue;
    let group = groups.get(tool.source_id);
    if (!group) {
      group = {
        id: tool.source_id,
        name: tool.source_name,
        total: 0,
        counts: {
          require_approval: 0,
          allow: 0,
          deny: 0,
          conditional: 0,
          disabled: 0,
          unavailable: 0,
          default: 0,
        },
      };
      groups.set(group.id, group);
    }
    group.counts[toolSetting(tool, fallback)]++;
    group.total++;
  }
  return groups;
}
