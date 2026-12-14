import type { ManagedAgentSummary, RuntimeSessionSummary } from '../types';
import type { GuideIntent } from './guide-steps';

export const AREAS = {
  tools: { label: 'Govern tools', icon: 'shield-check' },
  models: { label: 'Model gateway', icon: 'cpu' },
  factory: { label: 'Factory', icon: 'diagram-3' },
  everything: { label: 'Everything', icon: 'grid' },
} as const;
export type Area = keyof typeof AREAS;
type Focus = Exclude<Area, 'everything'>;

/** Order here is also the fallback order when switching off an exclusive page. */
export const AREA_PAGES = {
  tools: ['tools', 'clients', 'policies'],
  models: ['models', 'traffic', 'spend'],
  factory: [
    'flows',
    'executions',
    'proposals',
    'agents',
    'sessions',
    'trackers',
    'delivery',
    'artifacts',
  ],
  everything: [
    'agents',
    'sessions',
    'flows',
    'models',
    'tools',
    'policies',
    'trackers',
  ],
} as const;

export const PAGES = {
  tools: ['Tools', 'tools', 'tools'],
  clients: ['Connected clients', 'plug', 'tools?tab=clients'],
  policies: ['Policies', 'shield-lock', 'policies'],
  models: ['Models', 'cpu', 'ai-models'],
  traffic: ['Gateway traffic', 'activity', 'cost/gateway'],
  spend: ['Spend', 'cash-coin', 'cost/spend'],
  flows: ['Flows', '/images/flow.svg', 'flows'],
  executions: ['Executions', 'play-circle', 'flows/executions'],
  proposals: ['Flow proposals', 'file-earmark-check', 'flows/proposals'],
  agents: ['Agents', 'robot', 'agents'],
  sessions: ['Sessions', 'chat-left-text', 'runtime-sessions'],
  trackers: ['Trackers', '/images/git.svg', 'trackers'],
  delivery: ['Delivery reports', 'journal-check', 'delivery-reports'],
  artifacts: ['Artifacts', 'archive', 'artifacts'],
} as const;
export type AreaPage = keyof typeof PAGES;

/** Unlisted routes (including approvals, sessions, audit and settings) are shared. */
export function routeArea(path: string): Focus | undefined {
  const section = path.split('/')[2];
  if (['tools', 'policies', 'rule-editor'].includes(section)) return 'tools';
  if (['ai-models', 'api-usage', 'cost'].includes(section)) return 'models';
  if (
    [
      'flows',
      'flow-executions',
      'flow-conversations',
      'agents',
      'trackers',
      'issues',
      'delivery-reports',
      'artifacts',
      'worker-results',
    ].includes(section)
  )
    return 'factory';
  return undefined;
}

export function readArea(key: string): Area | undefined {
  try {
    const value = localStorage.getItem(key);
    if (value && Object.keys(AREAS).includes(value)) return value as Area;
  } catch {
    // A blocked storage area should still allow switching in memory.
  }
  return undefined;
}

/** Use the Overview's existing reads. Never infer from another member's traffic. */
export function inferArea(
  userId: string,
  agents: readonly Pick<
    ManagedAgentSummary,
    | 'id'
    | 'runtime_session_id'
    | 'owner_user_id'
    | 'mcp_proxy_configured'
    | 'model_gateway_configured'
    | 'last_activity_at'
    | 'total_requests'
  >[],
  sessions: readonly Pick<
    RuntimeSessionSummary,
    'id' | 'agent_id' | 'flow_id' | 'total_requests'
  >[],
  intent?: GuideIntent | null
): Area {
  const owned = agents.filter((agent) => agent.owner_user_id === userId);
  const signals = new Set<Focus>();
  for (const agent of owned) {
    const recent = sessions.filter((session) =>
      session.agent_id
        ? session.agent_id === agent.id
        : !!agent.runtime_session_id && session.id === agent.runtime_session_id
    );
    if (recent.some((s) => s.flow_id)) signals.add('factory');
    if (
      recent.some((s) => !s.flow_id && (s.total_requests ?? 0) > 0) ||
      (!recent.length &&
        agent.total_requests > 0 &&
        agent.model_gateway_configured)
    )
      signals.add('models');
    if (
      agent.mcp_proxy_configured &&
      agent.last_activity_at &&
      !agent.model_gateway_configured
    )
      signals.add('tools');
  }
  if (signals.size === 1) return [...signals][0];
  if (!signals.size && intent === 'govern') return 'tools';
  if (!signals.size && intent === 'flows') return 'factory';
  return 'everything';
}
