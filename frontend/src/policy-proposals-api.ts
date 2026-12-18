import { fetchWithAuth, getUserProfile, hasPermission } from './api';
import { REST_API_PREFIX } from './api-path';

export interface PolicyProposal {
  kind: 'policy_change';
  id: string;
  proposer: Record<string, string>;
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
    compared: number;
    changed: number;
  };
}

export const policyProposalsEndpoint = REST_API_PREFIX + '/policies/proposals';

/* The inbox previews pending reviews. Policies provides the paginated queue. */
export async function pendingPolicyProposals(): Promise<PolicyProposal[]> {
  const profile = await getUserProfile();
  if (!hasPermission(profile.permissions, 'manage_policies')) return [];
  const response = await fetchWithAuth(policyProposalsEndpoint + '?offset=0', {
    passive: true,
  });
  if (!response.ok) return [];
  const page: PolicyProposal[] = await response.json();
  return Array.isArray(page)
    ? page.filter(
        (row) => row.kind === 'policy_change' && row.status === 'pending'
      )
    : [];
}
