/**
 * Reads behind the new console's agent page: the range facts, the recent
 * cases and the five newest sessions. Import from the new console only.
 *
 * Each read goes through the frame's scoped cache when there is one, keyed by
 * agent, range and filter, so a revisit paints the last answer at once and
 * refreshes behind it. Nothing here reads a transcript or takes control.
 */
import { fetchWithAuth, getAccountAgent } from './api';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';
import type { SavedRead } from './console-read-cache';
import {
  querySessions,
  type SessionPage,
  type SessionState,
} from './session-reader-api';
import type { ManagedAgentDetailResponse } from './types';

export interface AgentRangeTotals {
  sessions: number | null;
  tool_calls: number | null;
  held: number | null;
  denied: number | null;
  last_seen: string | null;
}

export interface AgentRecentCase {
  id: string;
  kind: 'approval';
  tool_name: string;
  server_name: string | null;
  summary: string | null;
  status: string;
  did_not_run?: boolean;
  awaiting_poll?: boolean;
  /** Set when the agent asked again at its own prompt. */
  local_prompt?: 'ran' | 'unknown' | null;
  approver: string | null;
  approver_hidden: boolean;
  decided_by_rule: boolean;
  /** Set when no person decided: a setting, a bypass or the deadline did. */
  auto_approved_reason?: string | null;
  decided_by_ai?: boolean;
  /** The command and the agent's words for it, when it gave both. */
  arguments?: Record<string, unknown>;
  /** What the person who denied it wrote. */
  denial_reason?: string | null;
  requested_at: string;
  resolved_at: string | null;
  href: string;
}

export interface AgentActivity {
  totals: AgentRangeTotals;
  cases: AgentRecentCase[];
  cases_visible: boolean;
  next_cursor: string | null;
}

export class AgentPageReadError extends Error {
  constructor(public readonly status: number) {
    super('Agent page request failed (' + status + ')');
  }
}

export interface AgentRangeWindow {
  /** Stable key of the range ("last-30", or "custom:<from>:<to>"). */
  key: string;
  start: string;
  end?: string;
}

type Read<T> = { hit?: SavedRead<T>; refresh: Promise<T> };

function cached<T>(
  resource: string,
  filters: Record<string, string | number | boolean>,
  load: (signal?: AbortSignal) => Promise<T>,
  signal?: AbortSignal
): Read<T> {
  const cache = currentConsoleSession()?.cache;
  if (!cache || cache.disposed) return { refresh: load(signal) };
  return cache.read<T>({ resource, filters }, (inner) => load(inner), signal);
}

/** The counts of the range. A busy agent has many calls to count. */
export function readAgentFacts(
  agentId: string,
  range: AgentRangeWindow,
  signal?: AbortSignal
): Read<AgentActivity> {
  return readAgentActivity(agentId, range, { part: 'facts' }, signal);
}

/** The first page of recent cases of one agent, which is read at once. */
export function readAgentCases(
  agentId: string,
  range: AgentRangeWindow,
  signal?: AbortSignal
): Read<AgentActivity> {
  return readAgentActivity(agentId, range, { part: 'cases', limit: 5 }, signal);
}

/** One part of the activity. An older server answers with all of it. */
export function readAgentActivity(
  agentId: string,
  range: AgentRangeWindow,
  options: {
    part?: 'facts' | 'cases';
    limit?: number;
    cursor?: string | null;
  } = {},
  signal?: AbortSignal
): Read<AgentActivity> {
  const params = new URLSearchParams({ start_date: range.start });
  if (range.end) params.set('end_date', range.end);
  params.set('limit', String(options.limit ?? 5));
  if (options.cursor) params.set('cursor', options.cursor);
  if (options.part) params.set('parts', options.part);
  return cached<AgentActivity>(
    'agent-activity',
    {
      agent: agentId,
      range: range.key,
      cursor: options.cursor ?? '',
      limit: options.limit ?? 5,
      part: options.part ?? '',
    },
    async (inner) => {
      const response = await fetchWithAuth(
        REST_API_PREFIX +
          '/agents/' +
          encodeURIComponent(agentId) +
          '/activity?' +
          params,
        { signal: inner, cache: 'no-store' }
      );
      if (!response.ok) throw new AgentPageReadError(response.status);
      const value = (await response.json()) as Partial<AgentActivity> | null;
      // A server without this read, or a proxy page, is a failed read.
      if (
        !value ||
        typeof value.totals !== 'object' ||
        value.totals === null ||
        !Array.isArray(value.cases)
      )
        throw new AgentPageReadError(502);
      return value as AgentActivity;
    },
    signal
  );
}

/**
 * The five newest visible sessions of one agent by activity, with the total
 * from the same scoped count. The state filter limits only these rows and
 * the All sessions link.
 */
export function readAgentSessions(
  agentId: string,
  range: AgentRangeWindow,
  state: SessionState | null,
  signal?: AbortSignal
): Read<SessionPage> {
  return cached<SessionPage>(
    'agent-sessions',
    sessionsKey(agentId, range, state),
    (inner) => queryAgentSessions(agentId, range, state, inner),
    signal
  );
}

const sessionsKey = (
  agentId: string,
  range: AgentRangeWindow,
  state: SessionState | null
) => ({ agent: agentId, range: range.key, state: state ?? 'all' });

const queryAgentSessions = (
  agentId: string,
  range: AgentRangeWindow,
  state: SessionState | null,
  signal?: AbortSignal
): Promise<SessionPage> =>
  querySessions(
    {
      limit: 5,
      nest: true,
      filters: {
        version: 2,
        agent_id: agentId,
        state,
        start_date: range.start,
        end_date: range.end ?? null,
        sort: 'last_activity',
      },
    },
    signal
  );

/** Read the five rows beside the agent. Their card mounts after it. */
export function beginAgentSessions(
  agentId: string,
  range: AgentRangeWindow,
  state: SessionState | null
): { hit?: SavedRead<SessionPage>; answer?: Promise<SessionPage> } {
  const cache = currentConsoleSession()?.cache;
  if (!cache || cache.disposed) return {};
  const query = {
    resource: 'agent-sessions',
    filters: sessionsKey(agentId, range, state),
  };
  const hit = cache.peek<SessionPage>(query);
  const answer = cache.begin(query, (inner) =>
    queryAgentSessions(agentId, range, state, inner)
  );
  return { hit, answer };
}

/**
 * The newest visible session of the agent whatever the Activity filter, so
 * Talk always targets it even when the list shows ended sessions only.
 */
export function readNewestSession(
  agentId: string,
  signal?: AbortSignal
): Read<SessionPage> {
  return cached<SessionPage>(
    'agent-newest-session',
    { agent: agentId },
    (inner) =>
      querySessions(
        {
          limit: 1,
          nest: true,
          filters: { version: 2, agent_id: agentId, sort: 'last_activity' },
        },
        inner
      ),
    signal
  );
}

/**
 * The agent's identity. `project` runs before the answer is kept, so a price
 * the server withheld is never part of a kept copy.
 */
export function readAgentIdentity(
  agentId: string,
  project: (detail: ManagedAgentDetailResponse) => ManagedAgentDetailResponse
): Read<ManagedAgentDetailResponse> {
  return cached<ManagedAgentDetailResponse>(
    'agent-identity',
    { agent: agentId },
    async (inner) =>
      project(
        await getAccountAgent(
          agentId,
          { include: [], lightweight: true },
          inner
        )
      )
  );
}

/** What the agent cost in the range, for a reader who may see it. */
export function readAgentTotals(
  agentId: string,
  range: AgentRangeWindow,
  project: (detail: ManagedAgentDetailResponse) => ManagedAgentDetailResponse,
  signal?: AbortSignal
): Read<ManagedAgentDetailResponse> {
  return cached<ManagedAgentDetailResponse>(
    'agent-totals',
    { agent: agentId, range: range.key },
    async (inner) =>
      project(
        await getAccountAgent(
          agentId,
          {
            lightweight: true,
            include: ['aggregate'],
            start_date: range.start,
            end_date: range.end,
          },
          inner
        )
      ),
    signal
  );
}

/** Forget kept identities and amounts without stopping a read under way. */
export function forgetAgentCopies(
  ...resources: ('agent-identity' | 'agent-totals')[]
): void {
  currentConsoleSession()?.cache.expire(...resources);
}

/** Forget this agent's page reads after a change on the page. */
export function invalidateAgentPage(): void {
  const cache = currentConsoleSession()?.cache;
  cache?.invalidate('agent-activity');
  cache?.invalidate('agent-sessions');
  cache?.invalidate('agent-newest-session');
}
