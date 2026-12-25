/**
 * Agent-type approvals: which agent types (and versions) the account allows.
 * Core routes, every edition. Decisions are recorded and shown, not enforced.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

export type AgentApprovalState = 'approved' | 'unapproved' | 'unknown';
export type Verdict = 'needs_decision' | 'approved' | 'not_allowed';
export type AgentReason =
  | 'undecided'
  | 'version_unknown'
  | 'approved'
  | 'not_allowed'
  | 'below_minimum'
  | 'outside_pin'
  | 'blocked_version';

export interface AgentDecision {
  revision?: number;
  exact_version?: string | null;
  agent_kind: string;
  approval_state: AgentApprovalState;
  min_version: string | null;
  blocked_versions: string[];
  note: string | null;
  decided_by_user_id: string | null;
  decided_at: string | null;
}

export interface AgentVersionUse {
  version: string | null;
  verdict: Verdict;
  reason: AgentReason;
  device_count: number;
}

export interface AgentSighting {
  device: string;
  version: string | null;
  verdict: Verdict;
  reason: AgentReason;
  source: 'discovery' | 'runner';
  onboarded: boolean;
  candidate_id: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface AgentTypeUse {
  agent_kind: string;
  decision: AgentDecision | null;
  verdict: Verdict;
  device_count: number;
  not_onboarded_count: number;
  versions: AgentVersionUse[];
  devices: AgentSighting[];
  devices_truncated: boolean;
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface AgentInventory {
  items: AgentTypeUse[];
  counts: Record<Verdict, number>;
  versions_visible: boolean;
  /**
   * What sent the discovery reports; absent on older servers, where the
   * reporter is not known.
   */
  report_sources?: ReportSource[];
}

/** A discovery reporter: the Preloop CLI or the Claude Code plugin. */
export type ReportSource = 'cli' | 'claude_code_plugin';

export interface AgentDecisionEvent {
  exact_version?: string | null;
  revision?: number;
  id: string;
  created_at: string;
  agent_kind: string;
  previous_state: AgentApprovalState | null;
  new_state: AgentApprovalState;
  min_version: string | null;
  blocked_versions: string[];
  note: string | null;
  decided_by_user_id: string | null;
  decided_by: string | null;
}

export interface AgentPolicyUpdate {
  approval_state: AgentApprovalState;
  min_version: string | null;
  blocked_versions: string[];
  note: string | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents${path}`,
    init
  );
  if (!response.ok) {
    let detail = '';
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
      else if (Array.isArray(body.detail))
        detail = body.detail
          .map((d) =>
            String((d as { msg?: unknown }).msg ?? '').replace(
              /^Value error, /,
              ''
            )
          )
          .join(' ');
    } catch {
      // Fall back to the status below.
    }
    throw new Error(
      response.status === 403
        ? 'You do not have permission to change agent policy.'
        : detail || `Agent policy request failed (${response.status})`
    );
  }
  return response.json() as Promise<T>;
}

export const getAgentInventory = (): Promise<AgentInventory> =>
  request('/agent-inventory');

export async function getAgentDecisions(
  limit = 50
): Promise<AgentDecisionEvent[]> {
  return (
    await request<{ items: AgentDecisionEvent[] }>(
      `/agent-decisions?limit=${limit}`
    )
  ).items;
}

export const setAgentApproval = (
  agentKind: string,
  update: AgentPolicyUpdate
): Promise<AgentDecision> =>
  request(`/agent-approvals/${encodeURIComponent(agentKind)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(update),
  });

/** Parse a comma- or space-separated list of blocked versions. */
export function parseVersionList(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[\s,]+/)
        .map((v) => v.trim())
        .filter(Boolean)
    ),
  ];
}

/** One line describing an agent policy, for tables and confirmations. */
export function describeAgentPolicy(decision: AgentDecision | null): string {
  if (!decision || decision.approval_state === 'unknown') return 'Undecided';
  if (decision.approval_state === 'unapproved') return 'Not allowed';
  if (decision.exact_version) return 'Pinned · ' + decision.exact_version;
  const rules = [
    decision.min_version ? `${decision.min_version} or newer` : '',
    decision.blocked_versions.length
      ? `except ${decision.blocked_versions.join(', ')}`
      : '',
  ].filter(Boolean);
  return rules.length
    ? `Approved, ${rules.join(' ')}`
    : 'Approved, any version';
}
