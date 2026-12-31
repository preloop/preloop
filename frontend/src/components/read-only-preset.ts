import {
  confirmScriptReplacement,
  scriptLimit,
  scriptPresetName,
} from './script-preset';
import { css, html, nothing, type TemplateResult } from 'lit';
import {
  saveSuggestedRules,
  type BlanketRemovals,
  type DraftRule,
  type ExpectedPolicy,
  type PresetChoice,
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

/** Only this ordered, active pair is safe to carry through another review. */
function hasScriptPair(tool: PresetTool): boolean {
  const rules = tool.access_rules ?? [];
  return (
    (tool.inspection_profile === 'fetch' ||
      tool.inspection_profile === 'cloudflare') &&
    rules.length === 2 &&
    rules.every((r) => r.is_enabled && !!r.id) &&
    rules[0].id !== rules[1].id &&
    rules[0].action === 'require_approval' &&
    rules[0].condition_expression === 'code.writes' &&
    rules[1].action === 'allow' &&
    rules[1].condition_expression === 'code.read_only'
  );
}

/** Snapshot both decisions when keeping inspection, or the one blanket rule. */
export function expectedRules(
  tools: PresetTool[]
): Record<string, ExpectedPolicy> {
  return Object.fromEntries(
    tools.map((tool): [string, ExpectedPolicy] => {
      const [first, second] = tool.access_rules ?? [];
      if (!first) return [tool.name, null];
      const rule = { id: first.id, action: first.action };
      return [
        tool.name,
        hasScriptPair(tool)
          ? [rule, { id: second.id, action: second.action }]
          : rule,
      ];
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
          tool.destructive_hint,
          tool.inspection_profile,
          tool.config_id,
          tool.approval_workflow_id,
          tool.has_approval_condition,
          tool.access_rules,
        ])
      )
      .sort(),
  ]);
}

export const presetStyles = css`
  .read-preset > p {
    margin-block: var(--sl-spacing-x-small);
  }
  .read-preset .preset-tools {
    list-style: none;
    padding: 0;
    max-height: min(50vh, 26rem);
    margin-block: 0;
    overflow-wrap: anywhere;
  }
  .preset-tools li {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
    align-items: center;
    border-top: 1px solid var(--console-hairline);
    padding-block: var(--sl-spacing-x-small);
    font-size: var(--console-text-meta);
  }
  .preset-tools li > div {
    flex: 1 1 14rem;
    min-width: 0;
  }
  .preset-tools span {
    display: block;
    color: var(--console-meta-color);
  }
  .preset-tools sl-button {
    max-width: 100%;
  }
  .preset-tools sl-button::part(label) {
    white-space: normal;
    line-height: 1.4;
    padding-block: var(--sl-spacing-x-small);
  }
  @media (max-width: 767px), (pointer: coarse) {
    .preset-tools sl-button::part(base),
    .read-preset summary {
      box-sizing: border-box;
      min-height: 44px;
      align-content: center;
    }
  }
`;

export type Choices = ReadonlyMap<string, PresetChoice>;

/** Discard exceptions when the user, service, discovery or rules change. */
export class PresetSelection {
  private snapshot = '';
  private choices: Choices = new Map();
  private confirming = false;

  render(
    tools: PresetTool[],
    options: {
      snapshot: string;
      server: string;
      warning: TemplateResult | typeof nothing;
      cancel: TemplateResult | typeof nothing;
      busy: boolean;
      update: () => void;
      apply: (choices: Choices) => void;
      keepApprovals?: boolean;
    }
  ): TemplateResult {
    if (this.snapshot !== options.snapshot) {
      this.snapshot = options.snapshot;
      this.choices = new Map(
        tools
          .filter(hasScriptPair)
          .map((tool) => [tool.name, 'inspect' as const])
      );
    }
    const choices = this.choices;
    const set = (name: string, choice: PresetChoice): void => {
      if (options.busy || this.confirming || choices !== this.choices) return;
      this.choices = new Map(choices).set(name, choice);
      options.update();
    };
    const apply = async (): Promise<void> => {
      if (options.busy || this.confirming || choices !== this.choices) return;
      const removals = scriptRemovals(tools, choices);
      if (removals) {
        this.confirming = true;
        try {
          if (
            !(await confirmScriptReplacement(removals)) ||
            choices !== this.choices
          )
            return;
        } finally {
          this.confirming = false;
        }
      }
      options.apply(choices);
    };
    const action = (tool: PresetTool) => {
      const choice = choices.get(tool.name);
      return choice && choice !== 'default' ? choice : readPresetAction(tool);
    };
    const reads = tools.filter((tool) => action(tool) === 'allow');
    const held = tools.filter((tool) => action(tool) === 'require_approval');
    const inspected = tools.filter((tool) => action(tool) === 'inspect');
    const tooManyRules = tools.length + inspected.length > 5000;
    const conflicts = tools.filter(
      (tool) =>
        (!canSetBulkRule(tool) && !hasScriptPair(tool)) ||
        (options.keepApprovals &&
          readPresetAction(tool) === 'allow' &&
          action(tool) === 'allow' &&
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
    const changing = tools.filter(
      (tool) =>
        tool.access_rules?.length &&
        !hasScriptPair(tool) &&
        tool.access_rules[0].action !== action(tool)
    );
    const reason = (tool: PresetTool): string => {
      if (tool.read_only_hint === true)
        return options.server + ' marks this as read-only.';
      if (tool.read_only_hint === false)
        return options.server + ' marks this as not read-only.';
      return options.server + ' provides no read-only hint.';
    };
    const row = (tool: PresetTool): TemplateResult => {
      const name = tool.name;
      const inspect = action(tool) === 'inspect';
      const allowed = action(tool) === 'allow';
      const script = !!tool.inspection_profile;
      const scriptDecision = inspect
        ? 'Read-only scripts run. Writes need approval.'
        : allowed
          ? 'Every script runs without approval.'
          : 'Every script needs approval.';
      return html`<li>
        <div>
          <strong>${name}</strong>
          <span
            >${reason(tool)}
            ${tool.destructive_hint === true ? 'Marked destructive.' : ''}</span
          >
          ${
            script
              ? html`<b>${scriptDecision}</b>
                  ${inspect ? html`<span>${scriptLimit} ${tool.inspection_profile === 'unsupported' ? 'Enables JavaScript fetch inspection.' : ''}</span>` : nothing}`
              : nothing
          }
          ${choices.get(name) === 'allow' ? html`<b>You chose to run every call.</b>` : nothing}
        </div>
        ${
          hasScriptPair(tool)
            ? html`<span>Keep saved script rules</span>`
            : inspect || choices.get(name) === 'allow'
              ? html`<sl-button
                  size="small"
                  ?disabled=${options.busy}
                  aria-label=${'Undo choice for ' + name}
                  @click=${() => set(name, 'default')}
                  >Undo</sl-button
                >`
              : script
                ? html`<sl-button
                    size="small"
                    ?disabled=${options.busy}
                    aria-label=${scriptPresetName + ' · ' + name}
                    @click=${() => set(name, 'inspect')}
                    >${scriptPresetName}</sl-button
                  >`
                : !allowed
                  ? html`<sl-button
                      size="small"
                      ?disabled=${options.busy}
                      aria-label=${'Run ' + name + ' without approval'}
                      @click=${() => set(name, 'allow')}
                      >Run without approval</sl-button
                    >`
                  : nothing
        }
      </li>`;
    };
    const group = (label: string, rows: PresetTool[]): TemplateResult =>
      rows.length
        ? html`<details open>
            <summary>${label} (${rows.length})</summary>
            <ul class="preset-tools">
              ${rows.map(row)}
            </ul>
          </details>`
        : html`<div>${label} (0)</div>`;
    return html`<section class="read-preset">
      <strong>Server preset · All enabled tools</strong>
      <p>
        ${
          tools.some((t) => t.read_only_hint === true)
            ? 'By default, only tools marked read-only run without approval.'
            : 'Ask for all by default. No tools are marked read-only.'
        }
        Filters don’t change this list.
      </p>
      ${group('Run without approval', reads)} ${group('Need approval', held)}
      ${inspected.length ? group('Inspect scripts', inspected) : nothing}
      ${
        conflicts.length
          ? html`<p>Review conflicting rules before applying this preset.</p>
              <details open>
                <summary>
                  Existing rules to review (${conflicts.length})
                </summary>
                <ul>
                  ${conflicts.map((t) => html`<li>${t.name}</li>`)}
                </ul>
              </details>`
          : changing.length
            ? html`<details open>
                <summary>
                  Existing rules to replace (${changing.length})
                </summary>
                <ul>
                  ${changing.map((t) => html`<li>${t.name} · ${ruleActionLabel(t.access_rules?.[0]?.action)} → ${action(t) === 'inspect' ? 'Inspect scripts' : ruleActionLabel(action(t))}</li>`)}
                </ul>
              </details>`
            : nothing
      }
      ${held.length || inspected.length ? options.warning : nothing}
      ${tooManyRules ? html`<p role="alert">This preset exceeds 5,000 rules. Review fewer tools with script inspection or add their rules separately.</p>` : nothing}
      <div class="access-actions">
        ${options.cancel}
        ${conflicts.length || tooManyRules ? nothing : html`<sl-button variant="primary" ?loading=${options.busy} @click=${apply}>Apply preset</sl-button>`}
      </div>
    </section>`;
  }
}

function scriptRemovals(
  tools: PresetTool[],
  choices: Choices
): BlanketRemovals | undefined {
  const removals = tools.filter(
    (t) =>
      choices.get(t.name) === 'inspect' &&
      !hasScriptPair(t) &&
      t.access_rules?.length
  );
  return removals.length
    ? Object.fromEntries(
        removals.map((t) => {
          const { id, action } = t.access_rules![0];
          return [t.name, [{ id, action }]];
        })
      )
    : undefined;
}

/** Submit only the complete rechecked split, including the reviewed rules. */
export async function saveReadPreset(
  server: MCPServer,
  tools: PresetTool[],
  choices: Choices
): Promise<SavedSuggestedRule[]> {
  const review = Object.fromEntries(
    tools.map((t) => [
      t.name,
      {
        hint: typeof t.read_only_hint === 'boolean' ? t.read_only_hint : null,
        choice: choices.get(t.name) ?? 'default',
      },
    ])
  );
  const rules = tools.flatMap((t): DraftRule[] => {
    const tool = t.name;
    const choice = choices.get(tool);
    if (choice !== 'inspect')
      return [
        { tool, action: choice === 'allow' ? 'allow' : readPresetAction(t) },
      ];
    const enable_fetch_inspection = t.inspection_profile === 'unsupported';
    return [
      {
        tool,
        action: 'require_approval',
        expression: 'code.writes',
        enable_fetch_inspection,
      },
      {
        tool,
        action: 'allow',
        expression: 'code.read_only',
        enable_fetch_inspection,
      },
    ];
  });
  const results = await saveSuggestedRules(
    server.id,
    rules,
    expectedRules(tools),
    true,
    {
      review,
      removals: scriptRemovals(tools, choices),
    }
  );
  const key = (r: DraftRule) =>
    JSON.stringify([r.tool, r.action, r.expression ?? null]);
  const actions = new Set(results.map(key));
  if (
    results.length !== rules.length ||
    !rules.every((r) => actions.has(key(r)))
  )
    throw new Error('The server returned an incomplete result.');
  return results;
}

/** Check the saved decisions and their order against the fresh inventory. */
export function presetVerified(
  tools: PresetTool[],
  saved: SavedSuggestedRule[]
): boolean {
  const grouped = new Map<string, SavedSuggestedRule[]>();
  for (const result of saved) {
    const rows = grouped.get(result.tool) ?? [];
    rows.push(result);
    grouped.set(result.tool, rows);
  }
  return (
    tools.length === grouped.size &&
    tools.every((tool) => {
      const rules = tool.access_rules ?? [];
      const expected = grouped.get(tool.name);
      if (!expected || rules.length !== expected.length) return false;
      if (expected.length === 1)
        return canSetBulkRule(tool) && rules[0].action === expected[0].action;
      return (
        hasScriptPair(tool) &&
        expected.every(
          (r, i) =>
            rules[i].is_enabled &&
            rules[i].action === r.action &&
            rules[i].condition_expression === r.expression
        )
      );
    })
  );
}
