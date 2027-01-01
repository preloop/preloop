import type { PersonalDelivery } from './components/notification-receipts';
import {
  type AccessRule,
  fetchWithAuth,
  getUserProfile,
  hasPermission,
  type AuthFetchOptions,
} from './api';
import { REST_API_PREFIX } from './api-path';
import { SectionRefused } from './console-read-cache';
import { getConsoleReaderIdentity } from './utils/console-auth-identity';

export interface RuleBranch {
  tool: string;
  server: string;
  action: string;
  condition: string;
  when?: string;
  description?: string;
  before: string;
  otherwise: string;
  other_route?: string | null;
}

export interface RuleEffect {
  branches?: RuleBranch[];
  when?: string;
  description?: string;
  caller: string | null;
  caller_approves?: boolean;
  decision: string;
  recipient: string;
  cadence: string;
  condition?: string;
  risk: 'unknown' | 'loosens' | 'tightens' | 'reroutes' | 'same';
  groups: Array<{
    server: string;
    tools: string[];
    before: string;
    after: string;
  }>;
}

export interface ReopenRule {
  ids: string[];
  rule_id: string;
  member_id?: string;
  agent_id?: string;
  client_id?: string;
  action: AccessRule['action'];
  condition_expression: string | null;
  description: string | null;
  is_enabled: boolean;
  approval_behavior: AccessRule['approval_behavior'];
  workflow_id: string | null;
  member_decides: boolean;
}

export interface PolicyProposal extends PersonalDelivery {
  rule_changed?: boolean;
  rule_unavailable?: boolean;
  reopen_rule?: ReopenRule;
  proposer_name?: string;
  submitted_at?: string;
  reviewer_notified?: boolean | null;
  decided_by?: string;
  effect?: RuleEffect;
  current_effect?: RuleEffect;
  reason?: string;
  kind: 'policy_change';
  id: string;
  proposer: Record<string, string>;
  own_proposal?: boolean;
  can_withdraw?: boolean;
  can_resubmit?: boolean;
  resubmitted_as?: string;
  expires_at: string;
  status: string;
  summary: {
    added: number;
    changed: number;
    removed: number;
    loosens: boolean;
  };
  diff: {
    changes: Array<{ path: string; old_value: unknown; new_value: unknown }>;
  };
  checks: {
    schema: string;
    examples: Array<{ label: string; before: string; after: string }>;
    warnings: string[];
  };
  simulation: {
    days: number;
    sampled: number;
    changes?: Array<{
      tool: string;
      before: string;
      after: string;
      event_id?: string;
    }>;
    skipped?: Record<string, number>;
    compared: number;
    changed: number;
  };
}

export const policyProposalsEndpoint = REST_API_PREFIX + '/policies/proposals';

/** Keep the raw page boundary and distinguish a refused read from an empty queue. */
export async function policyProposalPage(
  options: Pick<AuthFetchOptions, 'signal' | 'isCurrent' | 'retryAuth'>
): Promise<{ pending: PolicyProposal[]; partial: boolean }> {
  const identity = getConsoleReaderIdentity();
  const isCurrent = () =>
    !!identity &&
    identity === getConsoleReaderIdentity() &&
    options.isCurrent?.() !== false;
  if (!isCurrent()) throw new SectionRefused();
  const response = await fetchWithAuth(
    policyProposalsEndpoint + '?offset=0&decidable=true',
    {
      passive: true,
      cache: 'no-store',
      ...options,
      isCurrent,
    }
  );
  if ([401, 403, 404].includes(response.status)) throw new SectionRefused();
  if (!response.ok) throw new Error('Could not check rule reviews.');
  const page: unknown = await response.json();
  options.signal?.throwIfAborted();
  if (!isCurrent()) throw new SectionRefused();
  if (!Array.isArray(page)) throw new Error('Invalid rule review page.');
  const ids = new Set<string>();
  const pending = page.filter((row) => {
    if (
      row?.kind !== 'policy_change' ||
      row.own_proposal ||
      !['pending', 'conflict'].includes(row.status) ||
      typeof row.id !== 'string' ||
      !row.id.trim() ||
      ids.has(row.id) ||
      !(Date.parse(row.expires_at) > Date.now())
    )
      return false;
    ids.add(row.id);
    return true;
  });
  return { pending, partial: page.length >= 50 };
}

/* The inbox previews pending reviews. Policies provides the paginated queue. */
export async function pendingPolicyProposals(
  signal?: AbortSignal
): Promise<PolicyProposal[]> {
  const identity = getConsoleReaderIdentity();
  const profile = await getUserProfile();
  if (
    identity !== getConsoleReaderIdentity() ||
    !hasPermission(profile.permissions, 'manage_policies')
  )
    return [];
  signal?.throwIfAborted();
  return (await policyProposalPage({ signal })).pending;
}
