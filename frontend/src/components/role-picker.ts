import { css, html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import { canonicalPermission } from '../permissions';
import type { Role } from '../types';
import {
  roleLabel,
  orderedRoles,
  roleTitle,
  moreRole,
} from '../utils/role-label';

// Labels describe individual grants. Never infer a grant from a role's name.
// Tool set writes check manage_account (tool_sets.can_manage).
export const permissionGroups: Record<string, Record<string, string>> = {
  Tools: { execute_tools: 'Use tools', view_tools: 'View tools' },
  Approvals: {
    decide_approvals: 'Approve or decline requests',
    view_approvals: 'View requests',
    manage_approval_routes: 'Manage approval routes',
  },
  Rules: {
    manage_tools: 'Manage tools (writes also require Change rules)',
    propose_rule_changes: 'Propose rule changes',
    manage_policies: 'Change rules',
    view_policies: 'View rules',
  },
  'Servers and tool sets': {
    create_mcp_servers: 'Create servers',
    manage_own_mcp_servers: 'Edit, connect, scan and delete your own servers',
    edit_mcp_servers: 'Edit any server',
    delete_mcp_servers: 'Delete any server',
    manage_mcp_servers: 'Scan any server',
    manage_account: 'Manage tool sets and account settings',
    view_mcp_servers: 'View servers',
  },
  People: {
    invite_users: 'Invite people',
    manage_users: 'Manage people',
    assign_roles: 'Assign roles',
    manage_teams: 'Manage team membership',
    create_teams: 'Create teams',
    edit_teams: 'Edit teams',
    delete_teams: 'Delete teams',
    view_users: 'View people',
    view_teams: 'View teams',
  },
  Billing: { manage_billing: 'Manage billing', view_billing: 'View billing' },
  Flows: {
    execute_flows: 'Run flows',
    create_flows: 'Create flows',
    edit_flows: 'Edit flows',
    delete_flows: 'Delete flows',
    view_flows: 'View flows',
  },
  'Model gateway': {
    create_ai_models: 'Add models',
    edit_ai_models: 'Edit models',
    delete_ai_models: 'Delete models',
    manage_budgets: 'Manage budgets',
    import_usage: 'Import usage',
    view_ai_models: 'View models',
    view_cost: 'View costs',
  },
  'Account and security': {
    close_account: 'Close the account',
    manage_kill_switch: 'Manage the emergency stop',
    view_audit_logs: 'View audit logs',
    view_admin_dashboard: 'View the admin dashboard',
    run_compliance: 'Run compliance checks',
    view_compliance: 'View compliance results',
  },
  'Agents and sessions': {
    manage_agents: 'Manage all agents',
    manage_own_agents: 'Manage your own agents',
    control_managed_agent: 'Control managed agents',
    view_agents: 'View agents',
    view_runtime_sessions: 'View sessions',
    manage_runtime_sessions: 'Manage sessions',
    search_session_content: 'Search session content',
    share_session_searches: 'Share saved searches',
    run_session_optimizations: 'Analyze sessions',
    view_others_work: 'View other people’s sessions and flow runs',
  },
};

type PermissionChoice = { name: string; label: string };

/** Use the same group, label and catalogue fallbacks on both access pages. */
export function groupPermissions(
  permissions: readonly {
    name: string;
    category: string;
    description?: string;
  }[]
): Map<string, PermissionChoice[]> {
  const groups = new Map<string, PermissionChoice[]>();
  for (const permission of permissions) {
    const p = { ...permission, name: canonicalPermission(permission.name) };
    const entry = Object.entries(permissionGroups).find(([, labels]) =>
      Object.prototype.hasOwnProperty.call(labels, p.name)
    );
    const title = entry?.[0] ?? roleLabel(p.category);
    const choices = groups.get(title) ?? [];
    if (choices.some((choice) => choice.name === p.name)) continue;
    choices.push({
      name: p.name,
      label: entry?.[1][p.name] ?? p.description ?? roleLabel(p.name),
    });
    groups.set(title, choices);
  }
  return groups;
}

const actions = new Map(
  Object.values(permissionGroups).flatMap((group) => Object.entries(group))
);
// Prefer the most consequential grants in the one-line preview.
const highlights = [
  'manage_billing',
  'manage_users',
  'manage_account',
  'manage_tools',
  'manage_policies',
  'propose_rule_changes',
  'manage_agents',
  'manage_own_agents',
  'manage_own_mcp_servers',
  'manage_trackers',
  'view_audit_logs',
  'run_compliance',
  'execute_tools',
  'decide_approvals',
  'execute_flows',
  'control_managed_agent',
  'view_cost',
  'view_tools',
  'view_flows',
  'view_agents',
];

/** Accept both current permission objects and legacy name-only responses. */
export function permissionNames(role: Role): string[] {
  return (role.permissions || [])
    .map((entry) => (typeof entry === 'string' ? entry : entry?.name))
    .filter((name): name is string => Boolean(name))
    .map(canonicalPermission);
}

/** One plain sentence naming a role's most consequential grants. */
export function roleSummary(role: Role): string {
  return summary(new Set(permissionNames(role)));
}

function summary(grants: Set<string>): string {
  const names = [...new Set([...highlights, ...grants])]
    .filter((key) => grants.has(key))
    .slice(0, 3)
    .map((key) => (actions.get(key) ?? roleLabel(key)).toLowerCase());
  return names.length
    ? `Can ${names.length === 1 ? names[0] : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]}.`
    : 'This role grants no permissions.';
}

function permissions(grants: Set<string>): TemplateResult {
  const other = [...grants]
    .filter((key) => !actions.has(key))
    .map((key) => roleLabel(key));
  const row = (
    title: string,
    can: string[],
    cannot: string[]
  ): TemplateResult =>
    html` <div class="permission-row">
      <strong>${title}</strong>
      <div>
        ${can.length ? html`<div class="can"><b>Can</b> ${can.join(' · ')}</div>` : nothing}
        ${cannot.length ? html`<div class="cannot"><b>Cannot</b> ${cannot.join(' · ')}</div>` : nothing}
      </div>
    </div>`;
  return html`
    ${Object.entries(permissionGroups).map(([title, labels]) => {
      const can: string[] = [],
        cannot: string[] = [];
      for (const [key, label] of Object.entries(labels)) {
        (grants.has(key) ? can : cannot).push(label);
      }
      return row(title, can, cannot);
    })}
    ${other.length ? row('Other access', other, []) : nothing}
  `;
}

interface Selection {
  title?: (role: Role) => string;
  ids: string[];
  disabled: boolean;
  toggle: (id: string, checked: boolean, box: HTMLInputElement) => void;
}

/** The same catalogue can be browsed on its own or used to assign roles. */
export function renderRoles(
  roles: Role[],
  selection?: Selection
): TemplateResult {
  const title = selection?.title ?? roleTitle;
  const sorted = orderedRoles(roles);
  const more = sorted.filter(moreRole);
  const selectedMore = more.filter((role) => selection?.ids.includes(role.id));
  const renderItem = (role: Role): TemplateResult => {
    const grants = new Set(permissionNames(role));
    const label = html`<span class="role-name">${title(role)}</span>`;
    return html`<div class="role-item">
      ${
        selection
          ? html`<sl-checkbox
              .checked=${live(selection.ids.includes(role.id))}
              ?disabled=${selection.disabled}
              @sl-change=${(event: Event) => {
                const box = event.currentTarget as HTMLInputElement;
                selection.toggle(role.id, box.checked, box);
              }}
              >${label}</sl-checkbox
            >`
          : label
      }
      ${
        Array.isArray(role.permissions)
          ? html` <span class="role-summary">${summary(grants)}</span>
              <details>
                <summary aria-label="What ${title(role)} can and cannot do">
                  Can / cannot
                </summary>
                ${permissions(grants)}
              </details>`
          : html`<span class="role-summary">Permissions unavailable.</span>`
      }
    </div>`;
  };
  return html`<div class="role-list">
    <div class="role-heading">
      <strong>Roles</strong>
      <a
        href="https://docs.preloop.ai/guide/users/roles/"
        target="_blank"
        rel="noopener"
        >Guide to roles</a
      >
    </div>
    <div class="role-hint">Roles add together, including roles from teams.</div>
    ${roles.length ? nothing : html`<p role="status">No roles available.</p>`}
    ${repeat(
      sorted.filter((role) => !moreRole(role)),
      (role) => role.id,
      renderItem
    )}
    ${
      more.length
        ? html`<details class="more-roles">
            <summary>
              More
              roles${
                selectedMore.length
                  ? ` · ${selectedMore.map(title).join(', ')} selected`
                  : ''
              }
            </summary>
            ${repeat(more, (role) => role.id, renderItem)}
          </details>`
        : nothing
    }
  </div>`;
}

// Native selects cannot contain interactive disclosures. Put the full
// comparison alongside the control, without changing its form values.
export function roleGuide(roles: Role[]): TemplateResult | typeof nothing {
  return roles.length
    ? html`<details class="role-guide">
        <summary>Compare roles and permissions</summary>
        ${renderRoles(roles)}
      </details>`
    : nothing;
}

export const roleStyles = css`
  .role-guide > summary {
    cursor: pointer;
    color: var(--console-link-color);
    font-size: var(--console-text-meta);
    margin-bottom: 8px;
  }
  .role-list {
    font-size: var(--console-text-meta, 13px);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  .role-heading,
  .role-item {
    display: flex;
    align-items: baseline;
    gap: 4px 12px;
    flex-wrap: wrap;
  }
  .role-heading {
    justify-content: space-between;
  }
  .role-name,
  .role-heading strong {
    font-weight: 600;
    font-size: var(--console-text-body, 14px);
  }
  .role-list summary,
  .role-list a {
    cursor: pointer;
    color: var(--console-link-color, var(--sl-color-primary-600));
  }
  .role-hint,
  .role-summary,
  .cannot {
    color: var(--console-meta-color, var(--sl-color-neutral-600));
  }
  .role-hint {
    margin-bottom: 8px;
  }
  .role-item,
  .more-roles {
    border-top: 1px solid var(--console-hairline);
    padding: 8px 0;
  }
  .role-item > details {
    flex-basis: 100%;
  }
  .role-summary {
    flex: 1 1 230px;
  }
  .more-roles[open] > summary {
    margin-bottom: 8px;
  }
  .permission-row {
    display: grid;
    grid-template-columns: minmax(84px, 26%) 1fr;
    gap: 12px;
    margin-top: 8px;
  }
  .permission-row b {
    margin-right: 4px;
  }
`;
