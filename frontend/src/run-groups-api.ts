/**
 * Typed client for the grouped Work reads (runs, flows and runners) and for
 * the work selections that apply one action to many of them.
 *
 * Every list read is server paged with an opaque cursor and its counts come
 * from separate count calls. Run reads share one filter snapshot: the first
 * groups read returns `as_of` and every later read of the same view echoes it,
 * so counts and pages agree while new runs arrive.
 */
import {
  ApiError,
  fetchWithAuth,
  type AuthFetchOptions,
  type RunnerRecord,
} from './api';
import type { GatewayTokenUsage } from './types';
import type {
  ExecutionModelUsage,
  ExecutionRunner,
} from './utils/execution-presentation';
import { REST_API_PREFIX } from './api-path';

export interface CursorList<T> {
  items: T[];
  next_cursor: string | null;
}

type Param = string | number | boolean | readonly string[] | null | undefined;

/** Encode a query, repeating array values and dropping empty ones. */
export function queryString(params: Readonly<Record<string, Param>>): string {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    if (Array.isArray(value)) {
      for (const item of value as readonly string[]) search.append(name, item);
    } else search.set(name, String(value));
  }
  const text = search.toString();
  return text ? '?' + text : '';
}

function detailOf(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string' && detail) return detail;
  const message = (detail as { message?: unknown } | null)?.message;
  return typeof message === 'string' && message ? message : fallback;
}

async function call<T>(
  path: string,
  fallback: string,
  init: Pick<
    AuthFetchOptions,
    'signal' | 'method' | 'isCurrent' | 'noReplay'
  > & { body?: unknown } = {}
): Promise<T> {
  const write = init.method && init.method !== 'GET';
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal: init.signal,
    isCurrent: init.isCurrent,
    noReplay: init.noReplay,
    method: init.method,
    passive: !write,
    headers:
      init.body === undefined
        ? undefined
        : { 'Content-Type': 'application/json' },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  const body = await response.json().catch(() => null);
  if (!response.ok)
    throw new ApiError(
      detailOf(body, fallback),
      response.status,
      undefined,
      (body as Record<string, unknown> | null) ?? undefined
    );
  return body as T;
}

const seg = encodeURIComponent;

// ---------------------------------------------------------------- Runs

export type RunGroupBy = 'flow' | 'outcome' | 'cause';
export type RunOutcome =
  'waiting' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'skipped';
export const RUN_OUTCOMES: readonly RunOutcome[] = [
  'waiting',
  'running',
  'failed',
  'cancelled',
  'succeeded',
  'skipped',
];

export interface RunFilters {
  flow_id?: string;
  search?: string;
  runner_id?: string;
  tracker_id?: string;
  status?: readonly RunOutcome[];
  exact_status?: string;
  cause?: string;
  include_skipped?: boolean;
  started_after?: string;
  started_before?: string;
  as_of?: string;
}

export interface RunLatest {
  id: string;
  flow_id: string;
  flow_name: string;
  subject: string | null;
  subject_url: string | null;
  start_time: string | null;
}

export interface RunGroup {
  key: string;
  label: string;
  runs: number;
  failed: number;
  affected_flows: number;
  latest: RunLatest | null;
  estimated_cost_usd: number | null;
  priced_runs: number | null;
}

export interface RunGroupPage extends CursorList<RunGroup> {
  as_of: string;
}

export interface RunCount {
  matched: number;
  total: number;
  /** Absent for a grouping the page did not ask about. */
  groups: Partial<Record<RunGroupBy, number>>;
}

export interface RunRow {
  id: string;
  flow_id: string;
  flow_name: string;
  status: string;
  outcome: RunOutcome;
  failure_category: string | null;
  cause_label: string | null;
  start_time: string | null;
  end_time: string | null;
  subject: string | null;
  subject_url: string | null;
  estimated_cost_usd: number | null;
  runner_name: string | null;
  agent_type?: string | null;
  model_alias?: string | null;
  models_used?: ExecutionModelUsage[];
  provider_name?: string | null;
  runner?: ExecutionRunner;
  has_session?: boolean;
  trigger_subject_ci?: string | null;
  trigger_subject_ci_url?: string | null;
  parked_at?: string | null;
  park_expires_at?: string | null;
  queued_reason?: string | null;
  routing_reason?: string | null;
  waiting_for_owner?: boolean;
  precheck_reason?: string | null;
  precheck_skip_count?: number | null;
  precheck_summary?: string | null;
  resume_of?: string | null;
  park_resume_of?: string | null;
  resume_totals?: {
    total_tokens: number;
    estimated_cost: number | null;
  } | null;
  token_usage?: GatewayTokenUsage | null;
  tool_calls_count?: number | null;
  can_stop: boolean;
  can_retry: boolean;
  retry_kind?:
    import('./actions/flow-execution-actions').ExecutionRetryKind | null;
  repair_stop_reason?: string | null;
}

function runParams(filters: RunFilters): Record<string, Param> {
  return { ...filters };
}

export function runGroups(
  by: RunGroupBy,
  filters: RunFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal
): Promise<RunGroupPage> {
  return call(
    '/runs/groups' + queryString({ by, ...runParams(filters), cursor, limit }),
    'Run groups could not refresh.',
    { signal }
  );
}

export function runCount(
  filters: RunFilters,
  signal?: AbortSignal
): Promise<RunCount> {
  return call(
    '/runs/count' + queryString(runParams(filters)),
    'Could not count runs.',
    { signal }
  );
}

export function groupRuns(
  by: RunGroupBy,
  key: string,
  filters: RunFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal,
  sort?: string
): Promise<CursorList<RunRow>> {
  return call(
    `/runs/groups/${seg(by)}/${seg(key)}/runs` +
      queryString({ ...runParams(filters), cursor, limit, sort }),
    'Could not load the runs of this group.',
    { signal }
  );
}

export function groupRunCount(
  by: RunGroupBy,
  key: string,
  filters: RunFilters,
  signal?: AbortSignal
): Promise<{ matched: number }> {
  return call(
    `/runs/groups/${seg(by)}/${seg(key)}/count` +
      queryString(runParams(filters)),
    'Could not count the runs of this group.',
    { signal }
  );
}

// ---------------------------------------------------------------- Flows

export type FlowGroupBy = 'preset' | 'tracker' | 'pool' | 'state';
export type FlowState = 'enabled' | 'paused' | 'draft' | 'retired';

export interface FlowFilters {
  type?: readonly string[];
  status?: readonly string[];
  stats_since?: string;
  search?: string;
  state?: FlowState;
  tracker_id?: string;
  pool?: string;
  last_run_before?: string;
  never_run?: boolean;
  include_retired?: boolean;
}

export interface FlowGroup {
  key: string;
  label: string;
  detail: string | null;
  flows: number;
  paused: number;
  retired: number;
  has_shared: boolean;
  has_unavailable_runs?: boolean;
  latest_status: string | null;
  latest_run_at: string | null;
}

export interface FlowItem {
  agent_type?: string;
  id: string;
  name: string;
  is_enabled: boolean;
  is_preset: boolean;
  is_shared: boolean;
  retired_at: string | null;
  config_revision: number | null;
  trigger_event_source: string | null;
  trigger_event_types: string[] | null;
  schedule_state?: unknown;
  last_run: { id: string; status: string; start_time: string | null } | null;
  total_runs: number | null;
}

export function flowGroups(
  by: FlowGroupBy,
  filters: FlowFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal
): Promise<CursorList<FlowGroup>> {
  return call(
    '/flows/groups' + queryString({ by, ...filters, cursor, limit }),
    'Could not refresh flows.',
    { signal }
  );
}

export function flowCount(
  filters: FlowFilters,
  signal?: AbortSignal
): Promise<{ matched: number; total: number }> {
  return call(
    '/flows/count' + queryString({ ...filters }),
    'Could not count flows.',
    {
      signal,
    }
  );
}

export function groupFlows(
  by: FlowGroupBy,
  key: string,
  filters: FlowFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal
): Promise<CursorList<FlowItem>> {
  return call(
    `/flows/groups/${seg(by)}/${seg(key)}/flows` +
      queryString({ ...filters, cursor, limit }),
    'Could not load the flows of this group.',
    { signal }
  );
}

export interface FlowLifecycle {
  id: string;
  is_enabled: boolean;
  retired_at: string | null;
}

export function retireFlow(
  id: string,
  configRevision?: number | null,
  request: Pick<AuthFetchOptions, 'isCurrent' | 'noReplay'> = {}
): Promise<FlowLifecycle> {
  return call(`/flows/${seg(id)}/retire`, 'Could not retire this flow.', {
    ...request,
    method: 'POST',
    body: configRevision == null ? {} : { config_revision: configRevision },
  });
}

export function restoreFlow(
  id: string,
  configRevision?: number | null,
  request: Pick<AuthFetchOptions, 'isCurrent' | 'noReplay'> = {}
): Promise<FlowLifecycle> {
  return call(`/flows/${seg(id)}/restore`, 'Could not restore this flow.', {
    ...request,
    method: 'POST',
    body: configRevision == null ? {} : { config_revision: configRevision },
  });
}

// ---------------------------------------------------------------- Runners

export type RunnerGroupBy = 'pool' | 'owner';

export interface RunnerFilters {
  search?: string;
  state?: 'online' | 'offline' | 'paused' | 'retired';
  pool?: string;
  owner_id?: string;
  include_retired?: boolean;
  availability?: 'available' | 'busy' | 'unknown';
}

export interface RunnerGroup {
  key: string;
  label: string;
  detail: string | null;
  runners: number;
  online: number;
  busy: number;
  paused: number;
  available: number;
  retired: number;
  /** Enabled flows routed to this pool (pool grouping only). */
  flows?: number;
  /** Distinct owners of the group's runners. */
  owners?: number;
}

export interface RunnerItem {
  id: string;
  name: string;
  owner_name: string | null;
  owner_id: string | null;
  status: string;
  paused: boolean;
  retired_at: string | null;
  capacity: number | null;
  concurrency: number | null;
  reported_concurrency: number | null;
  running: number;
  last_heartbeat: string | null;
  flow_execution_consent: string | null;
  labels: string[];
  is_owner: boolean;
  revision?: number;
  /** The full runner record, when the read asked for `detail`. */
  record?: RunnerRecord | null;
}

export function runnerGroups(
  by: RunnerGroupBy,
  filters: RunnerFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal
): Promise<CursorList<RunnerGroup>> {
  return call(
    '/runners/groups' + queryString({ by, ...filters, cursor, limit }),
    'Runner inventory unavailable.',
    { signal }
  );
}

export function runnerCount(
  filters: RunnerFilters,
  signal?: AbortSignal
): Promise<{ matched: number; total: number; pools: number }> {
  return call(
    '/runners/count' + queryString({ ...filters }),
    'Could not count runners.',
    { signal }
  );
}

export function groupRunners(
  by: RunnerGroupBy,
  key: string,
  filters: RunnerFilters,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal,
  detail = false
): Promise<CursorList<RunnerItem>> {
  return call(
    `/runners/groups/${seg(by)}/${seg(key)}/runners` +
      queryString({ ...filters, cursor, limit, detail: detail || undefined }),
    'Could not load the runners of this group.',
    { signal }
  );
}

export function retireRunner(
  id: string,
  expectedRevision?: number
): Promise<RunnerRecord> {
  return runnerWrite(
    id,
    'retire',
    {},
    expectedRevision,
    'Could not retire this runner.'
  );
}

// ---------------------------------------------------------- Runner impact

export type RunnerChangeKind = 'retire' | 'pause' | 'consent' | 'concurrency';
export type RunnerConsent = 'always' | 'ask_me' | 'never';
export type RunnerFlowEffect =
  'moves' | 'waits' | 'stranded' | 'allowed' | 'asks' | 'refused' | 'unchanged';

export interface RunnerImpactFlow {
  id: string;
  name: string;
  pool: string;
  other_eligible_runners: number;
  other_accepting_runners: number;
  queued: number;
  always_allowed: boolean;
  effect: RunnerFlowEffect;
}

export interface RunnerImpact {
  runner_id: string;
  revision: number;
  change: RunnerChangeKind;
  flows: RunnerImpactFlow[];
  hidden_flows: number;
  only_runner_for: number;
  running: number;
  queued: number;
  active_sessions: number;
  heartbeat: 'recent' | 'lost' | 'never';
  last_heartbeat: string | null;
  capacity: {
    configured: number;
    reported: number | null;
    effective: number;
    proposed: number | null;
    proposed_effective: number | null;
  } | null;
  consent: {
    current: RunnerConsent;
    proposed: RunnerConsent | null;
    always_allowed: number;
  } | null;
  blockers: string[];
  warnings: string[];
}

export interface DefaultPoolImpact {
  current: string;
  current_label: string;
  proposed: string;
  proposed_label: string;
  flows: Array<{ id: string; name: string; queued: number }>;
  hidden_flows: number;
  runners: number;
  accepting_runners: number;
  queued: number;
  warnings: string[];
  unchanged: boolean;
}

/** What one runner change would touch, read before it is applied. */
export function runnerImpact(
  id: string,
  change: RunnerChangeKind,
  options: { consent?: RunnerConsent; concurrency?: number } = {},
  signal?: AbortSignal
): Promise<RunnerImpact> {
  return call(
    `/runners/${seg(id)}/impact` + queryString({ change, ...options }),
    'Impact could not be read.',
    { signal }
  );
}

/** Flows that follow the account default and the runners of `pool`. */
export function defaultPoolImpact(
  pool: string | null,
  signal?: AbortSignal
): Promise<DefaultPoolImpact> {
  return call(
    '/runners/default-pool/impact' + queryString({ pool }),
    'Impact could not be read.',
    { signal }
  );
}

/** The runner changed after its impact was read: read it again. */
export class RunnerChangedError extends Error {
  constructor() {
    super('This runner changed. Review the impact again.');
  }
}

async function runnerWrite(
  id: string,
  path: 'consent' | 'concurrency' | 'scheduling' | 'retire',
  body: Record<string, unknown>,
  expectedRevision: number | undefined,
  fallback: string
): Promise<RunnerRecord> {
  try {
    return await call<RunnerRecord>(`/runners/${seg(id)}/${path}`, fallback, {
      method: path === 'retire' ? 'POST' : 'PATCH',
      body:
        expectedRevision === undefined
          ? body
          : { ...body, expected_revision: expectedRevision },
    });
  } catch (error) {
    const body = error instanceof ApiError ? error.detail : undefined;
    const code = (body?.detail as { code?: unknown } | undefined)?.code;
    if (
      error instanceof ApiError &&
      error.status === 409 &&
      code === 'runner_changed'
    )
      throw new RunnerChangedError();
    throw error;
  }
}

export function changeRunnerConsent(
  id: string,
  consent: RunnerConsent,
  expectedRevision?: number
): Promise<RunnerRecord> {
  return runnerWrite(
    id,
    'consent',
    { flow_execution_consent: consent },
    expectedRevision,
    'Could not change consent.'
  );
}

export function changeRunnerConcurrency(
  id: string,
  concurrency: number,
  expectedRevision?: number
): Promise<RunnerRecord> {
  return runnerWrite(
    id,
    'concurrency',
    { concurrency },
    expectedRevision,
    'Use a valid pool and supported limit.'
  );
}

export function changeRunnerScheduling(
  id: string,
  settings: { paused?: boolean; accept_untagged?: boolean },
  expectedRevision?: number
): Promise<RunnerRecord> {
  return runnerWrite(
    id,
    'scheduling',
    settings,
    expectedRevision,
    'Could not change scheduling.'
  );
}

// ---------------------------------------------------------------- Selections

export type WorkKind = 'run' | 'flow' | 'runner';
export type WorkAction = 'stop' | 'pause' | 'resume' | 'retire' | 'restore';

export type WorkScope =
  | { type: 'ids'; ids: string[] }
  | {
      type: 'query';
      filters: Record<string, unknown>;
      group: { by: string; key: string } | null;
      as_of?: string;
    };

export interface WorkSelectionRequest {
  kind: WorkKind;
  action: WorkAction;
  scope: WorkScope;
  exclude_ids: string[];
}

export type WorkItemOutcome =
  | 'eligible'
  | 'already'
  | 'blocked'
  | 'applied'
  | 'changed'
  | 'failed'
  | 'rejected';

export interface WorkItem {
  target_id: string;
  name: string;
  subject?: string | null;
  outcome: WorkItemOutcome;
  reason: string | null;
}

export interface WorkPreview {
  id: string;
  kind: WorkKind;
  action: WorkAction;
  expires_at: string;
  query_hash: string;
  eligible_count: number;
  already_count: number;
  blocked_count: number;
  changed_count: number;
  items_preview: WorkItem[];
  next_cursor: string | null;
}

export interface WorkProgress {
  id: string;
  kind?: WorkKind;
  action?: WorkAction;
  state: 'previewed' | 'applying' | 'applied' | 'expired';
  counts: {
    eligible: number;
    applied: number;
    already: number;
    changed: number;
    failed: number;
    rejected: number;
    blocked: number;
  };
  expires_at?: string;
}

/** The selection was reviewed too long ago; the person must review it again. */
export class SelectionExpiredError extends Error {
  constructor() {
    super('expired');
    this.name = 'SelectionExpiredError';
  }
}

export function previewSelection(
  request: WorkSelectionRequest
): Promise<WorkPreview> {
  return call('/work-selections/preview', 'Could not review this selection.', {
    method: 'POST',
    body: request,
  });
}

export function selectionItems(
  id: string,
  cursor: string | null,
  outcome?: WorkItemOutcome,
  limit = 50,
  signal?: AbortSignal
): Promise<CursorList<WorkItem>> {
  return call(
    `/work-selections/${seg(id)}/items` +
      queryString({ cursor, limit, outcome }),
    'Could not load the selection.',
    { signal }
  );
}

export async function applySelection(
  id: string,
  idempotencyKey: string
): Promise<WorkProgress> {
  try {
    return await call<WorkProgress>(
      `/work-selections/${seg(id)}/apply`,
      'Could not apply this change.',
      { method: 'POST', body: { idempotency_key: idempotencyKey } }
    );
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status === 409 &&
      error.message === 'expired'
    )
      throw new SelectionExpiredError();
    throw error;
  }
}

export function selectionProgress(
  id: string,
  signal?: AbortSignal
): Promise<WorkProgress> {
  return call(`/work-selections/${seg(id)}`, 'Could not check progress.', {
    signal,
  });
}
