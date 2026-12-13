/**
 * The cross-agent sessions list (`GET /api/v1/agent-sessions`), the
 * sessions-first home of the console and the mobile apps. See
 * docs/remote-control-api.md section 8.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';

export type AgentSessionStatus = 'running' | 'waiting_input' | 'idle' | 'ended';

export interface AgentSessionItem {
  runtime_session_id: string;
  managed_agent_id: string | null;
  agent_kind: string;
  agent_name: string | null;
  title: string | null;
  status: AgentSessionStatus;
  live: boolean;
  last_activity_at: string | null;
  last_exchange_at?: string | null;
  latest_seq: number;
  queued_prompts: number;
  control_online: boolean;
  control_offline_reason: string | null;
}

export interface AgentSessionPage {
  items: AgentSessionItem[];
  next_cursor: string | null;
}

/**
 * One page of conversations, live first, then by last activity.
 *
 * @param options.status `live`, `recent` or `all`.
 * @param options.limit Page size (server caps at 100).
 * @param options.cursor `next_cursor` of the previous page.
 * @param options.managedAgentId Only this agent's sessions.
 */
export async function listAgentSessions(
  options: {
    status?: 'live' | 'recent' | 'all';
    limit?: number;
    cursor?: string | null;
    managedAgentId?: string;
  } = {}
): Promise<AgentSessionPage> {
  const query = new URLSearchParams();
  query.set('status', options.status ?? 'all');
  query.set('limit', String(options.limit ?? 50));
  if (options.cursor) query.set('cursor', options.cursor);
  if (options.managedAgentId) {
    query.set('managed_agent_id', options.managedAgentId);
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agent-sessions?${query}`
  );
  if (!response.ok) throw new Error('Could not load sessions');
  return response.json();
}

/**
 * The agent's latest real conversation, or null for a fresh start.
 *
 * The list already leaves out sessions nobody talked in (onboarding and
 * presence sessions), so Talk never lands on one of those. Filtered by agent,
 * `all` reaches past the 7-day window, so an older conversation is found too.
 */
export async function latestConversationFor(
  agentId: string
): Promise<string | null> {
  const page = await listAgentSessions({
    status: 'all',
    limit: 1,
    managedAgentId: agentId,
  });
  // A server without the filter returns every agent's sessions.
  const match = page.items.find((item) => item.managed_agent_id === agentId);
  return match?.runtime_session_id ?? null;
}

/** Chip text for a list status; `ended` is the only one that cannot resume. */
export function agentSessionStatusLabel(status: AgentSessionStatus): string {
  switch (status) {
    case 'running':
      return 'Working';
    case 'waiting_input':
      return 'Needs you';
    case 'ended':
      return 'Ended';
    default:
      return 'Idle';
  }
}

/** Chip variant: needs-a-person is warning, everything else is a state. */
export function agentSessionStatusVariant(
  status: AgentSessionStatus
): 'warning' | 'neutral' {
  return status === 'waiting_input' ? 'warning' : 'neutral';
}
