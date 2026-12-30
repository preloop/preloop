/** Opt-in Sessions reads. Import this client from the new console only. */
import type { CoveredUse } from './utils/cost-label';
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type {
  AccountRuntimeSessionListResponse,
  SessionSearchResponse,
  TerminalLocation,
} from './types';
import type { ConsoleReadCache } from './console-read-cache';
import type { CaseRecord } from './work-case-api';

export type SessionState = 'live' | 'idle' | 'ended';
export interface SessionViewFilters {
  version: 2;
  agent_id?: string | null;
  agent_kind?: string | null;
  state?: SessionState | null;
  source?: string | null;
  workspace_id?: string | null;
  has_artifacts?: string | null;
  can_continue?: boolean;
  start_date?: string | null;
  end_date?: string | null;
  relative_minutes?: number | null;
  sort?: 'live' | 'last_activity' | 'started' | 'cost' | 'requests';
}

export interface SessionControl {
  herdr?: boolean;
  version: string;
  delivery: 'send' | 'queue' | 'blocked';
  mode: string | null;
  turn_state: string | null;
  controller: 'you' | 'other' | 'local' | 'unknown';
  can_release: boolean;
  queued_prompts: number;
  owner: boolean;
  blocked_reason?: string | null;
  offline_reason: string | null;
  remaining_turns: number | null;
  idle_deadline: string | null;
}

/** Every session below one session, at any depth, that this reader may see. */
export interface SubagentCounts {
  total: number;
  running: number;
  finished: number;
}

export interface SessionRow {
  owner_name?: string | null;
  controller_name?: string | null;
  machine?: string | null;
  same_owner_as_parent?: boolean;
  same_controller_as_parent?: boolean;
  same_machine_as_parent?: boolean;
  id: string;
  is_subagent?: boolean;
  /** The session that started this one, when this reader may see it. */
  parent?: { id: string; title: string } | null;
  subagents?: SubagentCounts | null;
  runtime_session_id: string | null;
  conversation_id: string | null;
  execution_id: string | null;
  flow_id: string | null;
  title: string;
  display_title: string;
  terminal_location: Pick<TerminalLocation, 'multiplexer' | 'tab_label'> | null;
  source: string;
  state: SessionState;
  agent_id: string | null;
  agent_kind: string | null;
  agent_name: string | null;
  model: string | null;
  started_at: string;
  last_activity_at: string;
  last_exchange_at: string | null;
  duration_seconds: number;
  turn_count: number;
  request_count: number;
  estimated_cost: number | null;
  cost_withheld?: boolean;
  currency?: string | null;
  unpriced_requests?: number | null;
  failed_requests?: number | null;
  /** Requests a subscription paid for; absent from an older server. */
  subscription?: CoveredUse | null;
  can_continue: boolean;
  control: SessionControl;
  match_id: string | null;
  excerpt: string | null;
}

export interface SessionQuery {
  query?: string;
  limit?: number;
  filters?: SessionViewFilters;
  cursor?: string | null;
  count_only?: boolean;
  find_scope?: string;
  include_snippet_text?: boolean;
  /** Leave out a subagent whose parent is in the same list. */
  nest?: boolean;
  /** Only the sessions this session started itself. */
  parent_id?: string;
}

export interface SessionPage {
  cost_withheld?: boolean;
  items: SessionRow[];
  total: number;
  /** Matching subagents that `nest` left out of `total`. */
  nested?: number;
  next_cursor: string | null;
  snapshot: string;
  coverage: 'indexed' | 'names_only' | null;
}

export interface ReaderTurn {
  last_gateway_id?: string | null;
  next_timestamp?: string | null;
  currency?: string | null;
  unpriced_requests?: number | null;
  /** Requests a subscription paid for; null when not all could be matched. */
  covered_requests?: number | null;
  request_count?: number | null;
  id: string;
  timestamp: string;
  prompt: string | null;
  /** A person prompted, and no text of it was recorded. */
  prompt_missing?: boolean;
  answer: string | null;
  status: string | null;
  turn: number | null;
  execution_id: string | null;
  model: string | null;
  total_tokens: number | null;
  estimated_cost: number | null;
  tools: Array<{
    id: string;
    name: string | null;
    decision: 'allowed' | 'held' | 'denied' | 'unknown';
  }>;
  tool_count: number;
  truncated: boolean;
}

export interface TurnWindow {
  cost_withheld?: boolean;
  items: ReaderTurn[];
  total: number;
  watermark: number;
  latest_seq: number;
  next_before: string | null;
  next_after: string | null;
  control: SessionControl;
  reset: boolean;
}

export interface SessionViewDefinition {
  name: string;
  query: string;
  filters: SessionViewFilters;
  visibility?: 'private' | 'account';
}

export interface SavedSessionView extends Omit<
  SessionViewDefinition,
  'filters'
> {
  id: string;
  owned_by_caller: boolean;
  visibility: 'private' | 'account';
  filters: SessionViewFilters | Record<string, unknown>;
  mode: 'keyword' | 'hybrid' | 'semantic';
}

export interface SessionViewMembers {
  items: Array<{ id: string; name: string }>;
  next_offset: number | null;
}

export type SessionViewDecision = 'allowed' | 'blocked' | 'indeterminate';
export interface SessionViewPreview {
  definition: SessionViewDecision;
  turn: SessionViewDecision;
}
export interface SessionViewProposal {
  saved_search_id?: string;
  draft: Pick<SavedSessionView, 'name' | 'query' | 'visibility' | 'filters'> &
    Partial<Pick<SavedSessionView, 'mode'>>;
}

export class SessionReadError extends Error {
  constructor(public readonly status: number) {
    super('Session request failed (' + status + ')');
  }
}

async function request<T>(
  path: string,
  signal?: AbortSignal,
  method = 'GET',
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    method,
    signal,
    cache: 'no-store',
    readOnly: path === '/sessions/query',
    ...(body === undefined
      ? {}
      : {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok) throw new SessionReadError(response.status);
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Search text stays in the POST body, including for filter-only counts. */
export function querySessions(
  query: SessionQuery = {},
  signal?: AbortSignal
): Promise<SessionPage> {
  return request('/sessions/query', signal, 'POST', { limit: 50, ...query });
}

export function resolveSession(
  id: string,
  signal?: AbortSignal
): Promise<SessionRow> {
  return request(
    '/sessions/resolve?' + new URLSearchParams({ session_id: id }),
    signal
  );
}

/** Read facts for already visible rows. Only an intentional search uses Find. */
export function readSessionFacts(
  ids: string[],
  startDate: string,
  related: boolean,
  signal: AbortSignal
): Promise<AccountRuntimeSessionListResponse> {
  const params = new URLSearchParams({
    start_date: startDate,
    limit: String(ids.length),
  });
  for (const id of ids) params.append('session_ids', id);
  if (related) params.set('include_related', 'true');
  return request('/runtime-sessions?' + params, signal);
}

/** The "In this case" blocks of a session or hosted thread. */
export interface SessionCase {
  kind: 'session';
  id: string;
  asked_by: {
    person: string | null;
    person_hidden: boolean;
    connection: string | null;
    sign_in: string | null;
    missing: boolean;
  };
  rules: {
    total: number;
    pending: number;
    /** Undecided calls whose agent has gone; not part of `pending`. */
    agent_gone?: number;
    approved: number;
    declined: number;
    other: number;
    rows: Array<{
      id: string;
      tool_name: string;
      server_name: string | null;
      rule_name: string | null;
      status: string;
      did_not_run?: boolean;
      awaiting_poll?: boolean;
      /** Set when the agent asked again at its own prompt. */
      local_prompt?: 'ran' | 'unknown' | null;
      agent_gone?: boolean;
      requested_at: string | null;
      href: string;
    }>;
    can_open: boolean;
    href: string | null;
  };
  result: {
    state: SessionState;
    ended_at: string | null;
    stop_reason: string | null;
    summary: string | null;
    summary_failure_reason?: string | null;
    /** Set only without a summary, while the account has summaries off. */
    summaries_off_since?: string | null;
    summaries_off_reason?: string | null;
    run_status: string | null;
    run_href: string | null;
  };
  cost: {
    visible: boolean;
    estimated_cost: number | null;
    currency: string;
    requests: number;
    unpriced_requests: number;
    failed_requests?: number;
    subscription?: CoveredUse | null;
    metered: boolean;
    /** Preloop's own requests about the session, left out of the estimate. */
    internal_cost?: number | null;
    spend_href: string | null;
  };
  record: CaseRecord;
}

/** Asked by, Rules evaluated, Result, Cost and Record for one session. */
export function readSessionCase(
  id: string,
  signal?: AbortSignal
): Promise<SessionCase> {
  return request('/cases/session/' + encodeURIComponent(id), signal);
}

/** Read the blocks beside the summary. The page asks for them next. */
export function beginSessionCase(
  cache: ConsoleReadCache,
  id: string,
  signal: AbortSignal
): void {
  cache.begin(
    { resource: 'session.case', filters: { id } },
    (inner) => readSessionCase(id, inner),
    signal
  );
}

export type TurnPosition =
  | { before: string }
  | { after: string }
  | { around: string }
  | { changed_since: number }
  | { count_only: true };
export type TurnTarget =
  { conversation_id: string } | { runtime_session_id: string };

export function readSessionTurns(
  target: TurnTarget,
  position?: TurnPosition,
  signal?: AbortSignal
): Promise<TurnWindow> {
  const path =
    'conversation_id' in target && target.conversation_id
      ? '/flow-conversations/' + encodeURIComponent(target.conversation_id)
      : 'runtime_session_id' in target && target.runtime_session_id
        ? '/runtime-sessions/' + encodeURIComponent(target.runtime_session_id)
        : null;
  if (!path) throw new Error('Missing turn target');
  const params = new URLSearchParams({ limit: '50' });
  for (const [key, value] of Object.entries(position ?? {}))
    params.set(key, String(value));
  return request(path + '/turns?' + params, signal);
}

const saved = '/runtime-sessions/search/saved';
// This reader handles both ranked offset results and cursor-based views.
const savedPath = (suffix = ''): string =>
  saved + suffix + '?max_filters_version=2';
const viewPath = (id: string, suffix = ''): string =>
  savedPath('/' + encodeURIComponent(id) + suffix);

export const sessionViews = {
  members(offset: number, signal: AbortSignal): Promise<SessionViewMembers> {
    return request(saved + '/preview/members?offset=' + offset, signal);
  },
  preview(
    proposal: SessionViewProposal,
    memberId: string,
    signal: AbortSignal
  ): Promise<SessionViewPreview> {
    return request(savedPath('/preview'), signal, 'POST', {
      ...proposal,
      member_id: memberId,
    });
  },
  list(
    offset = 0,
    signal?: AbortSignal
  ): Promise<{ items: SavedSessionView[]; total: number }> {
    return request(savedPath() + '&limit=50&offset=' + offset, signal);
  },
  get(id: string, signal?: AbortSignal): Promise<SavedSessionView> {
    return request(viewPath(id), signal);
  },
  create(view: SessionViewDefinition): Promise<SavedSessionView> {
    return request(savedPath(), undefined, 'POST', {
      visibility: 'private',
      ...view,
    });
  },
  update(
    id: string,
    changes: Partial<SessionViewDefinition>
  ): Promise<SavedSessionView> {
    return request(viewPath(id), undefined, 'PATCH', changes);
  },
  remove(id: string): Promise<void> {
    return request(viewPath(id), undefined, 'DELETE');
  },
  run(
    id: string,
    cursor?: string,
    signal?: AbortSignal,
    offset = 0
  ): Promise<{
    saved_search: SavedSessionView;
    search: SessionPage | SessionSearchResponse;
  }> {
    return request(viewPath(id, '/run'), signal, 'POST', {
      cursor,
      ...(offset ? { offset } : {}),
      limit: 50,
      nest: true,
    });
  },
};
