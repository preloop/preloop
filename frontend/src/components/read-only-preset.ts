import { html, nothing, type TemplateResult } from 'lit';
import {
  saveSuggestedRules,
  type SavedSuggestedRule,
  type UserProfile,
} from '../api';
import { canWriteToolRules } from '../permissions';
import { ruleActionLabel } from '../utils/rule-actions';
import { toolCountsAsEnabled, toolHasRules } from '../utils/tools-organisation';
import type { MCPServer } from './mcp-server-card';
import type { ToolWithRules } from './tools-editor-component';

type PresetTool = Omit<ToolWithRules, 'schema'>;

function readPresetAction(tool: PresetTool): 'allow' | 'require_approval' {
  return tool.read_only_hint === true ? 'allow' : 'require_approval';
}

/** Discovery uses the server connection, never a member's personal sign-in. */
export function canReviewPreset(
  server: MCPServer,
  user: UserProfile | null
): boolean {
  return (
    !!user?.id &&
    !user.enroll_only &&
    canWriteToolRules(user.permissions) &&
    (!server.account_id || user.account_id === server.account_id) &&
    server.status === 'active' &&
    !server.is_shared &&
    !server.read_only &&
    server.last_scan_at !== null &&
    (server.auth_type !== 'oauth' || server.connection_state === 'connected')
  );
}

export function enabledPresetTool(tool: PresetTool): boolean {
  return (
    tool.source === 'mcp' &&
    toolCountsAsEnabled(tool) &&
    !tool.missing_tool &&
    !tool.shadowed
  );
}

/** A bulk edit can change one active blanket rule or add a new one. */
export function canSetBulkRule(tool: PresetTool): boolean {
  const rules = tool.access_rules ?? [];
  return (
    !rules.length ||
    (rules.length === 1 &&
      rules[0].is_enabled &&
      ['', 'true'].includes(rules[0].condition_expression?.trim() || ''))
  );
}

/** Snapshot the rules that a bulk change would replace. */
export function expectedRules(
  tools: PresetTool[]
): Record<string, { id: string; action: string } | null> {
  return Object.fromEntries(
    tools.map((tool) => {
      const rule = tool.access_rules?.[0];
      return [tool.name, rule ? { id: rule.id, action: rule.action } : null];
    })
  );
}

export function approvalWarning(
  workflows: { is_default?: boolean }[]
): TemplateResult | typeof nothing {
  return workflows.some((policy) => policy.is_default)
    ? nothing
    : html`<p>
        Approval rules block calls until a default approval route is configured.
      </p>`;
}

export function completeInventory(
  server: MCPServer,
  tools: PresetTool[]
): boolean {
  const rows = tools.filter(
    (tool) =>
      tool.source === 'mcp' &&
      tool.source_id === server.id &&
      !tool.missing_tool
  );
  return (
    (server.tool_count == null || server.tool_count === rows.length) &&
    rows.every(
      (tool) =>
        tool.name &&
        typeof tool.is_enabled === 'boolean' &&
        Array.isArray(tool.access_rules)
    ) &&
    new Set(rows.map((tool) => tool.name)).size === rows.length
  );
}

export function presetService(server: MCPServer): string {
  return JSON.stringify([
    server.id,
    server.account_id,
    server.owner_user_id,
    server.grant_revision,
    server.name,
    server.url,
    server.updated_at,
    server.last_scan_at,
    server.auth_type,
    server.connection_mode,
    server.tool_prefix,
    server.status,
    server.connection_state,
    server.transport,
  ]);
}

/** Compare the reviewed targets independently of API row order or table filters. */
export function presetSnapshot(
  server: MCPServer,
  tools: PresetTool[],
  user: UserProfile | null,
  workflows: { id: string; is_default?: boolean }[]
): string {
  return JSON.stringify([
    user?.account_id,
    user?.id,
    presetService(server),
    workflows.find((policy) => policy.is_default)?.id,
    tools
      .map((tool) =>
        JSON.stringify([
          tool.name,
          tool.upstream_name,
          tool.read_only_hint,
          tool.config_id,
          tool.approval_workflow_id,
          tool.has_approval_condition,
          tool.access_rules,
        ])
      )
      .sort(),
  ]);
}

/** Both hosts review the very same split, including conflicts and replacements. */
export function renderReadPreset(
  tools: PresetTool[],
  options: {
    warning: TemplateResult | typeof nothing;
    cancel: TemplateResult | typeof nothing;
    busy: boolean;
    apply: () => void;
    keepApprovals?: boolean;
  }
): TemplateResult {
  const reads = tools.filter((tool) => readPresetAction(tool) === 'allow');
  const held = tools.filter(
    (tool) => readPresetAction(tool) === 'require_approval'
  );
  const conflicts = tools.filter(
    (tool) =>
      !canSetBulkRule(tool) ||
      (options.keepApprovals &&
        readPresetAction(tool) === 'allow' &&
        (tool.access_rules?.[0]?.action === 'require_approval' ||
          tool.approval_workflow_id ||
          tool.has_approval_condition)) ||
      (tool.access_rules?.length &&
        (!tool.access_rules[0].id ||
          !['allow', 'require_approval'].includes(
            tool.access_rules[0].action
          ))) ||
      (!tool.access_rules?.length && toolHasRules(tool))
  );
  const changing = tools.filter((tool) => {
    const current = tool.access_rules?.[0];
    return current && current.action !== readPresetAction(tool);
  });
  const group = (label: string, rows: PresetTool[]): TemplateResult =>
    rows.length
      ? html`<details>
          <summary>${label} (${rows.length})</summary>
          <ul>
            ${rows.map(
              (tool) =>
                html`<li>
                  ${tool.name}${
                    rows === changing
                      ? html` ·
                        ${ruleActionLabel(tool.access_rules?.[0]?.action)} →
                        ${ruleActionLabel(readPresetAction(tool))}`
                      : nothing
                  }
                </li>`
            )}
          </ul>
        </details>`
      : html`<div>${label} (0)</div>`;
  return html`<section class="read-preset">
    <strong
      >${reads.length ? 'Reads run, writes need approval' : 'Ask for all'}</strong
    >
    <p>
      ${
        reads.length
          ? 'Only tools the server marks read-only run without approval. All others need approval, including unmarked tools. Filters don’t change this list.'
          : 'The scan found no tools marked as reads. Every enabled tool in this review will require approval.'
      }
    </p>
    ${group('Run without approval', reads)} ${group('Need approval', held)}
    ${
      conflicts.length
        ? html`<p>Review conflicting rules before applying this preset.</p>
            ${group('Existing rules to review', conflicts)}`
        : changing.length
          ? group('Existing rules to replace', changing)
          : nothing
    }
    ${held.length ? options.warning : nothing}
    <div class="access-actions">
      ${options.cancel}
      ${
        conflicts.length
          ? nothing
          : html`<sl-button
              variant="primary"
              ?loading=${options.busy}
              @click=${options.apply}
              >Apply preset</sl-button
            >`
      }
    </div>
  </section>`;
}

/** Submit only the complete rechecked split, including the reviewed rules. */
export async function saveReadPreset(
  server: MCPServer,
  tools: PresetTool[]
): Promise<SavedSuggestedRule[]> {
  const results = await saveSuggestedRules(
    server.id,
    tools.map((tool) => ({
      tool: tool.name,
      action: readPresetAction(tool),
    })),
    expectedRules(tools),
    true
  );

  const actions = new Map(
    results.map((result) => [result.tool, result.action])
  );
  if (
    results.length !== tools.length ||
    !tools.every((tool) => actions.get(tool.name) === readPresetAction(tool))
  ) {
    throw new Error('The server returned an incomplete result.');
  }

  return results;
}

/** Match the saved actions against the fresh rule inventory before reporting success. */
export function presetVerified(
  tools: PresetTool[],
  saved: SavedSuggestedRule[]
): boolean {
  const byName = new Map(tools.map((tool) => [tool.name, tool]));
  return saved.every((result) => {
    const tool = byName.get(result.tool);
    return (
      tool &&
      canSetBulkRule(tool) &&
      tool.access_rules?.[0]?.action === result.action
    );
  });
}
