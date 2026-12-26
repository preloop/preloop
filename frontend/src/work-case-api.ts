/**
 * Reads behind the new console's approval and run cases. Import from the new
 * console only. Each read goes through the frame's scoped cache when there is
 * one, so a revisit paints the last answer at once and refreshes behind it.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';
import type { SavedRead } from './console-read-cache';
import { daysInWords } from './utils/records-format';

export type CaseKind = 'approval' | 'run' | 'session';

export interface CaseLink {
  kind: string;
  id: string;
  label: string;
  href: string;
}

export interface CaseRecordEvent {
  id: string;
  action: string;
  status: string | null;
  timestamp: string;
  actor: string | null;
  actor_hidden: boolean;
  expired: boolean;
  href: string;
}

export interface CaseRecord {
  retention_days: number;
  retention_class: string;
  can_open: boolean;
  events: CaseRecordEvent[];
  more: boolean;
  missing: boolean;
  href: string | null;
}

export interface CaseVote {
  actor: string | null;
  actor_hidden: boolean;
  mine: boolean;
  decision: 'approved' | 'declined';
  channel: string | null;
  at: string | null;
}

export interface ApprovalCase {
  kind: 'approval';
  id: string;
  status: string;
  tool_name: string;
  server_name: string | null;
  agent_name: string | null;
  requester: string | null;
  requester_hidden: boolean;
  sign_in: string | null;
  requested_at: string | null;
  resolved_at: string | null;
  rule: {
    source: 'snapshot' | 'current' | 'missing';
    rule_name: string | null;
    expression: string | null;
    explanation: string | null;
    rule_id: string | null;
  };
  routing: {
    workflow: string | null;
    approvers: string[];
    hidden_approvers: number;
    approvals_required: number;
    timeout_decision: string | null;
    expires_at: string | null;
    votes: CaseVote[];
  };
  my_decision: 'approved' | 'declined' | null;
  can_decide: boolean;
  can_approve?: boolean;
  cannot_decide_reason: string | null;
  receipt: {
    /** `awaiting_poll`: approved, and runs when the agent asks again. */
    state:
      | 'waiting'
      | 'awaiting_poll'
      | 'running'
      | 'received'
      | 'missing'
      | 'not_run';
    status: string | null;
    summary: string | null;
    /** Set when the audit log, not the tool's own result, says so. */
    ran_at?: string | null;
  };
  own_refusal: boolean;
  access_request_state?: string | null;
  rule_draft: {
    /** The link opens a blank rule for the tool, not one from this call. */
    blank?: boolean;
    propose_only?: boolean;
    tool_name: string;
    server_name: string | null;
    fields: string[];
    href: string;
  } | null;
  links: CaseLink[];
  record: CaseRecord;
  decided_href: string;
}

export interface RunAttempt {
  id: string;
  status: string;
  started_at: string | null;
  ended_at: string | null;
  estimated_cost: number | null;
  relation: 'this' | 'retried' | 'retry';
  href: string;
}

export interface RunApprovalEvidence {
  called_at: string;
  approval_id: string;
  tool_name: string;
  rule: 'matched' | 'default' | 'hook' | 'error' | 'unavailable';
  source: 'decision' | 'request' | null;
  status: 'pending' | 'approved' | 'declined' | 'expired' | 'cancelled';
  scope: 'once' | 'session' | 'always' | null;
  automatic: 'ai' | 'timeout' | 'unreviewed' | null;
  wait_seconds: number | null;
  deadline_passed: boolean;
  enforcement: 'allowed' | 'denied' | 'held' | 'timed_out' | null;
  outcome: 'succeeded' | 'failed' | 'refused' | 'cancelled' | null;
}

export interface RunCase {
  kind: 'run';
  id: string;
  status: string;
  flow_id: string;
  flow_name: string;
  owner: string | null;
  owner_hidden: boolean;
  started_at: string | null;
  ended_at: string | null;
  failure_category: string | null;
  evidence?: RunApprovalEvidence[];
  attempts: RunAttempt[];
  cost: {
    estimated_cost: number | null;
    total_tokens: number | null;
    input_tokens: number | null;
    output_tokens: number | null;
    api_requests: number | null;
    tool_calls: number | null;
    partial: boolean;
    unpriced_requests: number;
    metered: boolean;
    spend_href: string;
  } | null;
  publications: {
    provider: string;
    repository: string;
    pull_request: string;
    review_action: string;
    at: string | null;
  }[];
  publication_verified: boolean;
  can_retry: boolean;
  retry_kind?:
    import('./actions/flow-execution-actions').ExecutionRetryKind | null;
  can_stop: boolean;
  links: CaseLink[];
  record: CaseRecord;
}

export class CaseReadError extends Error {
  constructor(public readonly status: number) {
    super('Case request failed (' + status + ')');
  }
}

async function request<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal,
    cache: 'no-store',
  });
  if (!response.ok) throw new CaseReadError(response.status);
  return response.json();
}

function caseRead<T>(
  resource: string,
  id: string,
  path: string,
  signal?: AbortSignal
): { hit?: SavedRead<T>; refresh: Promise<T> } {
  const cache = currentConsoleSession()?.cache;
  if (!cache || cache.disposed) return { refresh: request<T>(path, signal) };
  return cache.read<T>(
    { resource, filters: { id } },
    (inner) => request<T>(path, inner),
    signal
  );
}

/** The approval case: a cached answer when there is one, and the refresh. */
export function readApprovalCase(
  id: string,
  signal?: AbortSignal
): { hit?: SavedRead<ApprovalCase>; refresh: Promise<ApprovalCase> } {
  return caseRead(
    'approval-case',
    id,
    '/cases/approval/' + encodeURIComponent(id),
    signal
  );
}

/** The run case: a cached answer when there is one, and the refresh. */
export function readRunCase(
  id: string,
  signal?: AbortSignal
): { hit?: SavedRead<RunCase>; refresh: Promise<RunCase> } {
  return caseRead(
    'run-case',
    id,
    '/cases/run/' + encodeURIComponent(id),
    signal
  );
}

/** Read the run case beside the run itself. The page asks for it next. */
export function beginRunCase(id: string, signal?: AbortSignal): void {
  currentConsoleSession()?.cache.begin(
    { resource: 'run-case', filters: { id } },
    (inner) => request<RunCase>('/cases/run/' + encodeURIComponent(id), inner),
    signal
  );
}

/** Drop a case from the frame cache after a decision, stop or retry. */
export function invalidateCase(kind: 'approval' | 'run'): void {
  currentConsoleSession()?.cache.invalidate(kind + '-case');
}

/**
 * The record line: "Kept for 1 year". Without a record it says why: the read
 * failed, or it has not answered yet.
 */
export function retentionText(
  record: CaseRecord | undefined,
  failed = false
): string {
  if (record)
    return record.retention_days < 0
      ? 'No scheduled removal'
      : `Kept for ${daysInWords(record.retention_days)}`;
  return failed
    ? 'Retention not shown: the case record did not load'
    : 'Checking how long this record is kept…';
}

/**
 * An estimated amount in its currency, the same way everywhere a case shows
 * one: "$0.0042", "$12.50". Amounts under one unit keep four decimals so a
 * small session is not shown as free.
 *
 * Args:
 *   value: The estimated amount.
 *   currency: ISO 4217 code; an unknown code falls back to "0.0042 XYZ".
 *
 * Returns:
 *   The formatted amount.
 */
export function formatEstimate(value: number, currency = 'USD'): string {
  const digits = value > 0 && value < 1 ? 4 : 2;
  try {
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency,
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }).format(value);
  } catch {
    return value.toFixed(digits) + ' ' + currency;
  }
}
