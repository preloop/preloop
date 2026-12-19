/**
 * Scoped adapter behind the Grant access wizard (#3197).
 *
 * Everything here composes endpoints that already exist (tool sets and their
 * bindings, invitations, roles, managed agents and agent credentials). The
 * plan is computed locally and never calls the server; `applyGrant` runs the
 * steps in an order that never leaves a caller broader than the plan says:
 * the restricting binding always lands before anything that adds access, and
 * a dedicated credential that cannot be bound is revoked before its token is
 * shown.
 */
import {
  ApiError,
  assignUserRole,
  cancelInvitation,
  getUserRoles,
  removeUserRole,
  createInvitation,
  createManagedAgent,
  createManagedAgentCredential,
  revokeManagedAgentCredential,
} from '../api';
import type { Role } from '../types';
import { toolSetRequest, type SetInput, type ToolSet } from './tool-sets';

export type GrantPath = 'person' | 'agent';
export type ReadMode = 'as_selected' | 'strict_read_only' | 'approve_changes';

export interface GrantTool {
  name: string;
  source: string;
  source_id?: string | null;
  upstream_name?: string | null;
  source_name?: string;
  missing_tool?: boolean;
  is_enabled?: boolean;
  read_only_hint?: boolean;
  code_inspection?: boolean;
  free_form_code?: boolean;
  shadowed?: boolean;
  is_supported?: boolean;
  access_rules?: { action: string; is_enabled: boolean }[];
  approval_workflow_id?: string | null;
}

export interface GrantDraft {
  path: GrantPath;
  /** Existing tool set id, or '' to create `newScope`. */
  toolSetId: string;
  newScope: SetInput | null;
  readMode: ReadMode;
  /** Person path. */
  memberId: string;
  /**
   * Tool set the chosen existing member or agent is assigned to now, from
   * `/tool-sets/callers`. Binding replaces it; revoke restores it.
   */
  previousToolSetId: string | null;
  previousToolSetName: string;
  inviteEmail: string;
  roleId: string;
  teamId: string;
  /** Agent path. */
  agentId: string;
  newAgentName: string;
  credentialName: string;
  expiresInDays: number;
  confirmedConnections: string[];
}

export function emptyDraft(path: GrantPath, toolSetId = ''): GrantDraft {
  return {
    path,
    toolSetId,
    newScope: null,
    readMode: 'as_selected',
    memberId: '',
    previousToolSetId: null,
    previousToolSetName: '',
    inviteEmail: '',
    roleId: '',
    teamId: '',
    agentId: '',
    newAgentName: '',
    credentialName: 'grant-access',
    expiresInDays: 90,
    confirmedConnections: [],
  };
}

export interface ToolDecision {
  tool: string;
  server: string;
  included: boolean;
  /** Why: which part of the policy decided. */
  source: string;
  restriction: 'allow' | 'deny' | 'require_approval' | 'inherited';
}

function matches(
  member: { mcp_server_id: string | null; tool_name: string | null },
  tool: GrantTool
): boolean {
  if (tool.source === 'builtin')
    return member.mcp_server_id === null && member.tool_name === tool.name;
  return (
    member.mcp_server_id === (tool.source_id ?? null) &&
    (member.tool_name === null || member.tool_name === tool.upstream_name)
  );
}

/** Own-request polling is independent of the tools selected for a set. */
export function isApprovalPoller(tool: GrantTool): boolean {
  return tool.source === 'builtin' && tool.name === 'get_approval_status';
}

/** Apply the read mode to a scope draft without touching the original. */
export function withReadMode(
  scope: SetInput,
  mode: ReadMode,
  tools: GrantTool[]
): SetInput {
  if (mode !== 'approve_changes')
    return {
      ...scope,
      read_only: mode === 'strict_read_only',
      approve_changes: false,
    };
  const rules = [...(scope.rules ?? [])];
  for (const tool of tools) {
    if (
      tool.read_only_hint ||
      tool.code_inspection ||
      tool.missing_tool ||
      isApprovalPoller(tool)
    )
      continue;
    const builtin = tool.source === 'builtin';
    if (!builtin && (tool.source !== 'mcp' || !tool.upstream_name)) continue;
    const selected =
      scope.members.some((m) => matches(m, tool)) ||
      (builtin && scope.include_builtins);
    if (!selected) continue;
    const id = builtin
      ? { mcp_server_id: null, tool_name: tool.name }
      : {
          mcp_server_id: tool.source_id ?? null,
          tool_name: tool.upstream_name!,
        };
    if (
      rules.some(
        (r) =>
          r.mcp_server_id === id.mcp_server_id && r.tool_name === id.tool_name
      )
    )
      continue;
    rules.push({ ...id, decision: 'require_approval' });
  }
  return { ...scope, read_only: false, approve_changes: true, rules };
}

/**
 * Locally derived tool decisions for a scope. This is a plan, not the
 * authoritative effective-access result: per-caller policy, conditions and
 * approval workflows are only summarised.
 */
export function scopeDecisions(
  scope: SetInput,
  tools: GrantTool[]
): ToolDecision[] {
  return tools
    .filter(
      (t) =>
        !t.missing_tool &&
        !isApprovalPoller(t) &&
        (t.source === 'mcp' || t.source === 'builtin')
    )
    .map((tool) => {
      const server =
        tool.source === 'builtin' ? 'Built-in' : tool.source_name || '';
      const id = tool.source === 'builtin' ? tool.name : tool.upstream_name;
      const rule = scope.rules?.find(
        (r) =>
          r.mcp_server_id ===
            (tool.source === 'builtin' ? null : tool.source_id) &&
          r.tool_name === id
      );
      const member = scope.members.some((m) => matches(m, tool));
      const builtinAll = tool.source === 'builtin' && scope.include_builtins;
      const base = { tool: tool.name, server };
      if (!scope.enabled)
        return {
          ...base,
          included: false,
          source: 'Tool set disabled',
          restriction: 'deny' as const,
        };
      if (!member && !builtinAll)
        return {
          ...base,
          included: false,
          source: 'Not selected',
          restriction: 'deny' as const,
        };
      if (tool.is_enabled === false)
        return {
          ...base,
          included: false,
          source: 'Disabled in All tools',
          restriction: 'deny' as const,
        };
      if (tool.shadowed || tool.is_supported === false)
        return {
          ...base,
          included: false,
          source: tool.shadowed
            ? 'Hidden by a name conflict'
            : 'Unavailable in All tools',
          restriction: 'deny' as const,
        };
      if (scope.read_only && !tool.read_only_hint && !tool.code_inspection)
        return {
          ...base,
          included: false,
          source: 'Strict read-only excludes writes',
          restriction: 'deny' as const,
        };
      if (
        scope.approve_changes &&
        !tool.read_only_hint &&
        rule?.decision !== 'deny'
      )
        return {
          ...base,
          included: true,
          source: tool.code_inspection
            ? 'Inspected reads run'
            : 'Changes need approval',
          restriction: 'require_approval' as const,
        };
      if (rule)
        return {
          ...base,
          included: rule.decision !== 'deny',
          source: 'Tool set rule',
          restriction: rule.decision,
        };
      const inherited =
        tool.access_rules?.some((r) => r.is_enabled) ||
        tool.approval_workflow_id;
      return {
        ...base,
        included: true,
        source: inherited ? 'Inherited from All tools' : 'Account defaults',
        restriction: 'inherited' as const,
      };
    });
}

/** Readable capability summary for a role; never infers admin. */
export function roleCapabilities(role: Role): string[] {
  return role.permissions
    .map((p) => (typeof p === 'string' ? p : p.description || p.name))
    .map((p) => p.replace(/_/g, ' '));
}

export function endpointFor(
  slug: string,
  origin = window.location.origin
): string {
  return `${origin}/mcp/v1/sets/${slug}`;
}

export interface PlanStep {
  id: string;
  label: string;
  /** True when this step adds access (so it must run after restrictions). */
  broadens: boolean;
}

export function validate(draft: GrantDraft, connections: string[]): string[] {
  const issues: string[] = [];
  if (!draft.toolSetId && !draft.newScope) issues.push('Choose a tool set.');
  if (draft.newScope) {
    if (!draft.newScope.name.trim() || !draft.newScope.slug)
      issues.push('Name the new tool set.');
    if (!draft.newScope.members.length && !draft.newScope.include_builtins)
      issues.push('Select at least one tool for the new tool set.');
  }
  if (draft.path === 'person') {
    if (
      !draft.memberId &&
      !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(draft.inviteEmail)
    )
      issues.push('Choose a member or enter an email to invite.');
    if (!draft.roleId) issues.push('Choose a role explicitly.');
  } else {
    if (!draft.agentId && !draft.newAgentName.trim())
      issues.push('Choose an agent or name a new one.');
    if (!draft.credentialName.trim()) issues.push('Name the credential.');
    const missing = connections.filter(
      (c) => !draft.confirmedConnections.includes(c)
    );
    if (missing.length)
      issues.push(
        'Confirm the upstream connection for ' + missing.join(', ') + '.'
      );
  }
  return issues;
}

/** The non-mutating plan, in the exact order `applyGrant` runs it. */
export function planSteps(
  draft: GrantDraft,
  scopeName: string,
  roleName: string,
  reviewed = false
): PlanStep[] {
  const steps: PlanStep[] = [];
  if (draft.newScope)
    steps.push({
      id: 'scope',
      label: `Create tool set ${draft.newScope.name} (no one is assigned yet)`,
      broadens: false,
    });
  const replaces =
    draft.previousToolSetId && draft.previousToolSetId !== draft.toolSetId
      ? `, replacing their assignment to ${draft.previousToolSetName || 'another tool set'}${reviewed ? '' : ' (Revoke restores it)'}`
      : '';
  if (draft.path === 'person') {
    if (draft.memberId) {
      steps.push({
        id: 'bind',
        label: `Assign the member to ${scopeName}${replaces}`,
        broadens: false,
      });
      steps.push({ id: 'role', label: `Add role ${roleName}`, broadens: true });
    } else {
      steps.push({
        id: 'invite',
        label: reviewed
          ? `Invite ${draft.inviteEmail} with role ${roleName} and ${scopeName}. Access starts on acceptance.`
          : `Invite ${draft.inviteEmail} with role ${roleName}. Pending until accepted; no access before then. Assign ${scopeName} after they join.`,
        broadens: true,
      });
    }
  } else {
    steps.push(
      draft.agentId
        ? {
            id: 'bind',
            label: `Assign the agent to ${scopeName}${replaces}`,
            broadens: false,
          }
        : {
            id: 'agent',
            label: `Register agent ${draft.newAgentName} already assigned to ${scopeName}`,
            broadens: false,
          }
    );
    steps.push({
      id: 'credential',
      label: `Create dedicated credential ${draft.credentialName}, expiring in ${draft.expiresInDays} days`,
      broadens: true,
    });
    steps.push({
      id: 'key',
      label: `Limit that credential to ${scopeName}; revoke it if this fails`,
      broadens: false,
    });
  }
  return steps;
}

export interface GrantProgress {
  done: string[];
  toolSet?: ToolSet;
  agentId?: string;
  memberId?: string;
  invitationId?: string;
  invitationUnconfirmed?: boolean;
  invitationEmailSent?: boolean;
  invitationExpiresAt?: string;
  credentialId?: string;
  credentialAgentId?: string;
  roleId?: string;
  /** Binding replaced by this grant, restored by `revokeGrant`. */
  previousToolSetId?: string | null;
}

export interface GrantResult {
  progress: GrantProgress;
  /** One-time secret. Callers must not persist or log it. */
  token?: string;
  error?: string;
}

/**
 * Run the plan. Completed steps in `progress` are skipped, so a retry after a
 * partial failure resumes without duplicating the tool set or the agent.
 */
export async function applyGrant(
  draft: GrantDraft,
  existing: ToolSet | null,
  previous: GrantProgress = { done: [] },
  review?: {
    revision?: string;
    current?: () => boolean;
    sameSession?: () => boolean;
  }
): Promise<GrantResult> {
  const progress: GrantProgress = { ...previous, done: [...previous.done] };
  // A retry that grants a role or credential must recheck the reviewed limit.
  if (
    review &&
    !progress.done.includes('role') &&
    !progress.done.includes('credential')
  ) {
    progress.done = progress.done.filter((step) => step !== 'bind');
  }
  const checkScope = (): void => {
    if (review?.current && !review.current())
      throw new Error('Access changed. Review access again.');
  };
  const step = async (id: string, run: () => Promise<void>) => {
    if (progress.done.includes(id)) return;
    checkScope();
    await run();
    progress.done.push(id);
  };
  let token: string | undefined;
  try {
    await step('scope', async () => {
      if (!draft.newScope) {
        progress.toolSet = existing ?? undefined;
        return;
      }
      progress.toolSet = await toolSetRequest<ToolSet>(
        '',
        'POST',
        draft.newScope
      );
    });
    const setId = progress.toolSet?.id ?? draft.toolSetId;
    if (!setId) throw new Error('The tool set is unavailable.');
    if (review && (draft.memberId || draft.agentId) && !review.revision) {
      throw new Error('Review the current access before applying.');
    }
    const binding = {
      tool_set_id: setId,
      ...(review?.revision ? { revision: review.revision } : {}),
    };
    if (draft.path === 'person') {
      if (draft.memberId) {
        await step('bind', async () => {
          await toolSetRequest(
            `/principals/users/${encodeURIComponent(draft.memberId)}`,
            'PUT',
            binding
          );
          progress.memberId = draft.memberId;
          progress.previousToolSetId = draft.previousToolSetId;
        });
        await step('role', async () => {
          const held = await getUserRoles(draft.memberId);
          checkScope();
          if (held.some((role) => role.id === draft.roleId)) return;
          await assignUserRole(draft.memberId, draft.roleId);
          progress.roleId = draft.roleId;
        });
      } else {
        await step('invite', async () => {
          const uncertain =
            'Could not confirm the invitation. Check People before sending another.';
          if (progress.invitationUnconfirmed) throw new Error(uncertain);
          try {
            const invite = await createInvitation(
              {
                email: draft.inviteEmail,
                role_ids: [draft.roleId],
                team_ids: draft.teamId ? [draft.teamId] : [],
                ...(review ? { tool_set_id: setId } : {}),
              },
              { isCurrent: review?.current }
            );
            checkScope();
            progress.invitationId = invite.id;
            progress.invitationExpiresAt = invite.expires_at;
            if (review) progress.invitationEmailSent = invite.email_sent;
          } catch (error) {
            if (!review || (error instanceof ApiError && error.status < 500))
              throw error;
            progress.invitationUnconfirmed = true;
            throw new Error(uncertain);
          }
        });
      }
    } else {
      await step(draft.agentId ? 'bind' : 'agent', async () => {
        if (draft.agentId) {
          await toolSetRequest(
            `/principals/agents/${encodeURIComponent(draft.agentId)}`,
            'PUT',
            binding
          );
          progress.agentId = draft.agentId;
          progress.previousToolSetId = draft.previousToolSetId;
        } else {
          const agent = await createManagedAgent({
            display_name: draft.newAgentName.trim(),
            tool_set_id: setId,
          });
          progress.agentId = agent.id;
        }
      });
      const agentId = progress.agentId!;
      await step('credential', async () => {
        if (progress.credentialId && progress.credentialAgentId) {
          // A previous attempt could not clean up its credential; finish that
          // before minting another one.
          await revokeManagedAgentCredential(
            progress.credentialAgentId,
            progress.credentialId
          );
          progress.credentialId = undefined;
        }
        checkScope();
        const minted = await createManagedAgentCredential(agentId, {
          name: draft.credentialName.trim(),
          expires_in_days: draft.expiresInDays,
        });
        progress.credentialId = minted.credential.id;
        progress.credentialAgentId = agentId;
        const keyId = minted.credential.api_key_id;
        try {
          checkScope();
          if (!keyId) throw new Error('The credential has no key to limit.');
          await toolSetRequest(`/keys/${encodeURIComponent(keyId)}`, 'PUT', {
            tool_set_id: setId,
          });
          checkScope();
        } catch (error) {
          // Never hand out a credential broader than the plan.
          // A closed form can clean up, but a different account must not.
          if (review?.sameSession && !review.sameSession()) throw error;
          const reason = (error as Error).message;
          try {
            await revokeManagedAgentCredential(agentId, minted.credential.id);
          } catch (revokeError) {
            // Keep the id so Retry or Undo can finish the cleanup.
            throw new Error(
              'Could not limit the new credential, and revoking it failed: ' +
                (revokeError as Error).message +
                ' Use Undo completed steps to revoke it. ' +
                reason
            );
          }
          progress.credentialId = undefined;
          throw new Error(
            'Could not limit the new credential, so it was revoked. ' + reason
          );
        }
        token = minted.token;
        progress.done.push('key');
      });
    }
  } catch (error) {
    return { progress, error: (error as Error).message };
  }
  return { progress, token };
}

/**
 * Undo what `applyGrant` added. A binding that replaced another tool set is
 * put back; a binding that replaced none is kept, because clearing it removes
 * a ceiling and would broaden access. Returns step errors.
 */
export async function revokeGrant(progress: GrantProgress): Promise<string[]> {
  const errors: string[] = [];
  const attempt = async (run: () => Promise<unknown>) => {
    try {
      await run();
    } catch (error) {
      errors.push((error as Error).message);
    }
  };
  if (progress.credentialId && progress.credentialAgentId)
    await attempt(() =>
      revokeManagedAgentCredential(
        progress.credentialAgentId!,
        progress.credentialId!
      )
    );
  if (progress.invitationId)
    await attempt(() => cancelInvitation(progress.invitationId!));
  if (progress.memberId && progress.roleId)
    await attempt(() => removeUserRole(progress.memberId!, progress.roleId!));
  const previous = progress.previousToolSetId;
  if (previous && progress.done.includes('bind')) {
    const subject = progress.memberId
      ? `/principals/users/${encodeURIComponent(progress.memberId)}`
      : `/principals/agents/${encodeURIComponent(progress.agentId!)}`;
    await attempt(() =>
      toolSetRequest(subject, 'PUT', { tool_set_id: previous })
    );
  }
  return errors;
}
