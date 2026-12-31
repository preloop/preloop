/**
 * Console client for Delivery Report runs (`${REST_API_PREFIX}/delivery-reports`).
 *
 * The report itself is the run's stored result document
 * (`preloop.delivery_report/v1`, see backend/preloop/services/delivery_report.py);
 * the types below name only the fields the console reads.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { PermissionError, permissionErrorFromResponse } from './permissions';

export type PurposeVerdict =
  'covered' | 'partial' | 'unverified' | 'no_criteria';

export interface DeliveryReportRow {
  id: string;
  flow_id: string;
  flow_name: string | null;
  status: string;
  report_status: string | null;
  started_at: string | null;
  ended_at: string | null;
  window: { from: string | null; to: string | null };
  projects: string[];
  /** How many repositories a failed setup was for, when its error says so. */
  targeted_repositories?: number | null;
  shipped: number;
  closed: number;
  closed_unverified: number;
  proposals: number;
  cost_usd?: number | null;
  cost_per_pr?: number | null;
  cost?: {
    per_pull_request: number | null;
    of: number;
    counted: number;
    shown: boolean;
    subtotal: number | null;
    sessions: string;
  };
  delivered?: boolean;
  /** Older servers leave the reason for a missing price unspecified. */
  cost_withheld?: boolean;
}

/** A report flow whose latest scheduled runs failed in a row. */
export interface DeliveryReportFailingFlow {
  flow_id: string;
  flow_name: string | null;
  consecutive_failures: number;
  latest_execution_id: string;
  latest_failure_category: string | null;
  reason: string;
}

export interface DeliveryReportList {
  items: DeliveryReportRow[];
  total: number;
  /** Absent from servers that predate the flag. */
  failing_flows?: DeliveryReportFailingFlow[];
}

export interface Criterion {
  text: string;
  met: boolean | null;
  evidence: string[];
}

export interface Purpose {
  verdict?: PurposeVerdict;
  source?: string;
  criteria?: Criterion[];
}

export interface RiskFlag {
  flag: string;
  evidence?: string[];
  source?: string;
}

export interface ShippedChange {
  ref: string;
  title?: string | null;
  url?: string | null;
  project?: string | null;
  area?: string | null;
  author?: string | null;
  merged_at?: string | null;
  issues?: string[];
  summary?: string | null;
  purpose?: Purpose;
  risk_flags?: RiskFlag[];
  evidence_gaps?: string[];
  metadata_only?: string | null;
  cost_usd?: number | null;
}

/** Which Jira projects in the report have completion verdicts switched on. */
export interface JiraVerdicts {
  enabled?: string[];
  not_enabled?: string[];
  /** Closed tickets of the enabled projects, and how many have a verdict. */
  closed?: number;
  audited?: number;
  docs_url?: string;
}

export interface ClosedIssue {
  ref: string;
  title?: string | null;
  url?: string | null;
  updated_at?: string | null;
  closed_by?: string[];
  purpose?: Purpose;
}

export interface OpenItem {
  kind: 'pull_request' | 'issue';
  ref: string;
  title?: string | null;
  url?: string | null;
  age_days?: number;
  draft?: boolean;
}

export interface ReopenRequest {
  ref: string;
  title?: string | null;
  url?: string | null;
  revision: string;
  reason?: string | null;
  evidence?: string[];
  /** The run reopened the issue itself under the policy. */
  applied?: boolean;
}

export interface FollowUp {
  title?: string | null;
  ref?: string | null;
  reason?: string | null;
  evidence?: string[];
  /** Set when the run opened the issue itself under the report policy. */
  issue_url?: string | null;
}

/** A decision stored on the run for one proposal (`proposal_actions`). */
export interface ProposalDecision {
  kind: 'open_issue' | 'reopen' | 'dismiss';
  status: 'pending' | 'unconfirmed' | 'applied' | 'dismissed';
  issue_url?: string | null;
  reason?: string | null;
  revision?: string | null;
  at?: string | null;
}

export interface Ratio {
  total?: number;
  linked?: number;
  with_criteria?: number;
  with_evidence?: number;
}

export interface ReportSummary {
  shipped?: number;
  closed?: number;
  closed_unverified?: number;
  risk_flagged?: number;
  open_past_window?: number;
  follow_ups_proposed?: number;
  reopen_requests?: number;
  evidence_gaps?: number;
  linkage?: Ratio;
  criteria_availability?: Ratio;
  evidence_availability?: Ratio;
  closed_verdicts?: Partial<Record<PurposeVerdict, number>>;
  assessments_skipped_for_budget?: boolean;
}

export interface ReviewerWeekReference {
  project_id: string;
  reviewer_flow_id: string;
  as_of: string;
}

export async function getReviewerWeek(
  ref: ReviewerWeekReference
): Promise<unknown> {
  const query = new URLSearchParams({
    reviewer_flow_id: ref.reviewer_flow_id,
    as_of: ref.as_of,
  });
  const result = await readJson<{ cost_withheld?: boolean }>(
    `${REST_API_PREFIX}/projects/${encodeURIComponent(ref.project_id)}/reviewer-week?${query}`
  );
  if (!result || result.cost_withheld)
    throw new PermissionError('Spend is restricted.', 'view_cost');
  return result;
}

export interface DeliveryReportDocument {
  velocity_path?: string;
  pull_request_cost?: import('./pull-request-cost').Coverage & {
    per_pull_request: import('./pull-request-cost').Average;
  };
  reviewer_week?: ReviewerWeekReference;
  status?: string;
  reason?: string;
  window?: { from?: string | null; to?: string | null };
  summary?: ReportSummary;
  shipped?: ShippedChange[];
  closed_issues?: ClosedIssue[];
  jira_verdicts?: JiraVerdicts | null;
  open_past_window?: OpenItem[];
  follow_ups?: FollowUp[];
  reopen_requests?: ReopenRequest[];
  /** Decisions by proposal key: `follow_up:<index>` or `reopen:<ref>`. */
  proposal_actions?: Record<string, ProposalDecision>;
  open_questions?: { question: string; ref?: string | null }[];
  delta?: {
    previous_report?: Record<string, unknown> | null;
    open_questions?: {
      question: string;
      ref?: string | null;
      status: string;
    }[];
  };
  spend?: {
    cost_usd?: number | null;
    total_tokens?: number | null;
    limit_usd?: number | null;
    skipped_for_budget?: string[];
  };
}

export interface DeliveryReportActions {
  open_issue: boolean;
  reopen: boolean;
  dismiss: boolean;
}

export interface DeliveryReportDetail extends DeliveryReportRow {
  report: DeliveryReportDocument;
  stale_reopen_requests: Record<string, string>;
  actions: DeliveryReportActions;
  rerun_projects?: string[];
}

export interface DeliveryReportAttention {
  fingerprint: string;
  id: string;
  started_at: string | null;
  projects: string[];
  proposals: {
    key: string;
    kind: 'reopen' | 'follow_up';
    title: string;
    reason: string | null;
    stale_reason: string | null;
    unconfirmed: boolean;
  }[];
}

export interface ExecutionPullRequest {
  url: string;
  state: 'open' | 'merged' | 'closed' | null;
  revision: string | null;
  purpose_verdict: PurposeVerdict | null;
}

async function readJson<T>(
  url: string,
  signal?: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(url, {
    signal,
    ...(body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
    cache: 'no-store',
    retryAuth: false,
  });
  if (response.status === 401)
    throw new PermissionError('Report access changed.', 'view_flows');
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok)
    throw Object.assign(new Error(`HTTP ${response.status}`), {
      status: response.status,
    });
  return (await response.json()) as T;
}

/** Exports must check each work page and the final summary independently. */
export function readDeliveryExport<T>(
  path: string,
  body?: unknown
): Promise<T> {
  return readJson(REST_API_PREFIX + path, undefined, body);
}

export function listDeliveryReports(
  params: {
    limit: number;
    offset: number;
    since?: string | null;
  },
  signal?: AbortSignal
): Promise<DeliveryReportList> {
  const query = new URLSearchParams({
    limit: String(params.limit),
    offset: String(params.offset),
  });
  if (params.since) query.set('since', params.since);
  return readJson(`${REST_API_PREFIX}/delivery-reports?${query}`, signal);
}

export function getDeliveryReport(
  id: string,
  signal?: AbortSignal
): Promise<DeliveryReportDetail> {
  return readJson(
    `${REST_API_PREFIX}/delivery-reports/${encodeURIComponent(id)}`,
    signal
  );
}

export function getDeliverySummary<T extends DeliveryReportDetail>(
  id: string,
  signal: AbortSignal
): Promise<T> {
  return readJson(
    `${REST_API_PREFIX}/delivery-reports/${encodeURIComponent(id)}/summary`,
    signal
  );
}

export type DeliveryReportAction =
  | { kind: 'open_issue'; index: number; title?: string }
  | { kind: 'reopen'; ref: string; reason?: string }
  | { kind: 'dismiss'; key: string; reason: string };

/** Why the server refused an action, from its `{code, message}` detail. */
export class DeliveryReportActionError extends Error {
  constructor(
    message: string,
    readonly code: string | null,
    readonly status: number
  ) {
    super(message);
  }
}

/** Report changes must never be resubmitted by authentication or redirect. */
async function submitReportChange<T>(path: string, body: unknown): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    method: 'POST',
    noReplay: true,
    retryAuth: false,
    redirect: 'error',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (response.ok) return response.json();
  let detail: unknown = null;
  try {
    detail = (await response.json())?.detail;
  } catch {
    // A body that is not JSON keeps the generic message below.
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const d = detail as { message: string; code?: string };
    throw new DeliveryReportActionError(
      d.message,
      d.code ?? null,
      response.status
    );
  }
  throw new DeliveryReportActionError(
    typeof detail === 'string' ? detail : `HTTP ${response.status}`,
    null,
    response.status
  );
}

/**
 * Act on a proposal: open the follow-up, reopen the issue, or dismiss.
 * The click is the approval; the server refuses a stale reopen request and
 * a proposal that was already decided.
 */
export function actOnDeliveryReport(
  id: string,
  action: DeliveryReportAction
): Promise<{ key: string; decision: ProposalDecision }> {
  return submitReportChange(
    `/delivery-reports/${encodeURIComponent(id)}/actions`,
    action
  );
}

export function rerunDeliveryReport(
  detail: DeliveryReportDetail,
  project: string
): Promise<{ id: string }> {
  return submitReportChange(
    `/flows/${encodeURIComponent(detail.flow_id)}/trigger`,
    {
      delivery_report_project: project,
      payload: { window: detail.window },
    }
  );
}
