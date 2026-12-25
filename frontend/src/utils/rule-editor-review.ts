import {
  APPROVAL_ROUTES_PATH,
  fetchWithAuth,
  type AccessRule,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { ApprovalWorkflow, Tool } from '../components/tool-card';
import { toolKey } from './rule-journey';

interface Server {
  id: string;
  name?: string;
  is_shared?: boolean;
  read_only?: boolean;
}

export class ReviewChanged extends Error {}

export const reviewedWrite = { retryAuth: false };

/** A review cannot join a read that began before the editor was opened. */
export async function readCurrent<T>(path: string): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    cache: 'no-store',
  });
  if (!response.ok)
    throw new Error('Could not verify the current rule. Reopen the editor.');
  return response.json();
}

export async function editorProfile(): Promise<UserProfile> {
  const profile = await readCurrent<UserProfile>('/auth/users/me');
  if (
    !profile?.id ||
    !profile.account_id ||
    profile.enroll_only ||
    (profile.permissions != null && !Array.isArray(profile.permissions))
  )
    throw new Error('Your current permissions are unavailable.');
  return profile;
}

export function editorIdentity(profile: UserProfile): string {
  return JSON.stringify([
    profile.account_id,
    profile.id,
    profile.person_id,
    profile.permissions && [...profile.permissions].sort(),
  ]);
}

export function writableTools(tools: Tool[], servers: Server[]): Tool[] {
  const byId = new Map<string, Server | null>();
  for (const server of servers)
    byId.set(server.id, byId.has(server.id) ? null : server);
  const names = new Set<string>();
  const repeated = new Set<string>();
  for (const server of servers) {
    if (!server.name) continue;
    const name = server.name.toLowerCase();
    if (names.has(name)) repeated.add(name);
    names.add(name);
  }
  const seen = new Set<string>();
  const duplicate = new Set<string>();
  for (const tool of tools) {
    const key = toolKey(tool);
    if (seen.has(key)) duplicate.add(key);
    seen.add(key);
  }
  return tools.filter((tool) => {
    if (duplicate.has(toolKey(tool))) return false;
    if (tool.source !== 'mcp') return true;
    const server = tool.source_id && byId.get(tool.source_id);
    return (
      server &&
      !server.is_shared &&
      !server.read_only &&
      !!tool.source_name &&
      (!server.name || server.name === tool.source_name) &&
      !repeated.has(tool.source_name.toLowerCase())
    );
  });
}

/** Only the reviewed targets participate. Unrelated policy edits can proceed. */
export function toolSnapshot(tool: Tool): string {
  return JSON.stringify([
    toolKey(tool),
    tool.source_name,
    tool.upstream_name,
    tool.config_id,
    tool.is_enabled,
    tool.approval_workflow_id,
    tool.read_only_hint,
    tool.destructive_hint,
    tool.free_form_code,
    tool.access_rules,
    tool.caller_rules,
  ]);
}

export async function checkTools(tools: Tool[]): Promise<void> {
  const [inventory, servers] = await Promise.all([
    readCurrent<Tool[]>('/tools'),
    tools.some((tool) => tool.source === 'mcp')
      ? readCurrent<Server[]>('/mcp-servers')
      : [],
  ]);
  const available = new Map(
    writableTools(inventory, servers).map((tool) => [toolKey(tool), tool])
  );
  for (const tool of tools) {
    const current = available.get(toolKey(tool));
    if (
      !current ||
      current.missing_tool ||
      current.shadowed ||
      current.is_supported === false ||
      toolSnapshot(current) !== toolSnapshot(tool)
    )
      throw new ReviewChanged(
        (tools.length > 1 ? tool.source_name + ' / ' + tool.name + ' · ' : '') +
          'The tool or its rules changed. Reopen the editor to review them.'
      );
  }
}

export function uniqueWorkflow(
  flows: ApprovalWorkflow[],
  name: string | null | undefined
): ApprovalWorkflow | undefined {
  if (!name) return undefined;
  const matches = flows.filter((w) => w.name === name);
  return matches.length === 1 ? matches[0] : undefined;
}

export async function checkWorkflow(workflow: ApprovalWorkflow): Promise<void> {
  const flows = await readCurrent<ApprovalWorkflow[]>(APPROVAL_ROUTES_PATH);
  const current = uniqueWorkflow(flows, workflow.name);
  if (!current || JSON.stringify(current) !== JSON.stringify(workflow))
    throw new ReviewChanged(
      'The approval route changed. Reopen the editor to review the destination.'
    );
}

/** The policy export numbers conditions in ascending priority order. */
export function reviewedIndex(
  tool: Tool,
  target?: AccessRule
): number | undefined {
  if (!target) return undefined;
  const ordered = [...(tool.access_rules ?? [])].sort(
    (a, b) => a.priority - b.priority
  );
  const position = ordered.findIndex((rule) => rule.id === target.id);
  if (
    position === -1 ||
    ordered.filter((r) => r.id === target.id).length !== 1 ||
    ordered.filter((r) => r.priority === target.priority).length !== 1
  )
    throw new ReviewChanged('The original rule is missing or ambiguous.');
  return position;
}
