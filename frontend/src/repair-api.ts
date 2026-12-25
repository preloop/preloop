/**
 * Client for Fix and run again and hosted review setup (#3260).
 *
 * Every write carries a request id chosen once per confirmed plan. A response
 * lost to a timeout or a dropped connection is reconciled by reading that id
 * back before another submit is offered, so a retry never starts twice.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type { AIModelPrice } from './types';
import type { Action } from './services/action-catalogue';
import { previewAction } from './services/action-preview';
import type { AccessSample } from './components/what-this-allows';

export type ReviewTemplate = Action['preview'];
export type CheckBranch = 'signin' | 'rule' | 'prompt' | 'limit' | 'external';

/** Present the catalogue wording only with the server's evaluated samples. */
export function reviewSentence(
  template: ReviewTemplate | undefined,
  fields: Record<string, string>,
  samples: AccessSample[] = []
): string {
  if (!template || (template.what_this_allows && !samples.length)) return '';
  return previewAction(
    { preview: template },
    fields,
    samples.map(({ preview, tool_name, label }) => ({
      call: label || tool_name,
      sign_in: preview.credential.upstream?.mode || 'Unknown',
      rule: preview.controlling?.detail || 'No restriction',
      decider: preview.approval_route?.workflow_name || 'No reviewer',
      decision: (
        {
          allowed: 'allow',
          approval_required: 'require_approval',
          blocked: 'deny',
          indeterminate: 'unknown',
        } as const
      )[preview.outcome],
    }))
  ).sentence;
}

export class RepairApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly detail: unknown
  ) {
    super(message);
  }
}

/** Fields a repair may save before the new attempt. */
export type RepairChanges = {
  prompt_template?: string;
  ai_model_id?: string;
  max_iterations?: number;
  max_total_tokens?: number;
  max_budget?: number;
  timeout_seconds?: number;
};

export type RepairPlan = {
  execution_id: string;
  flow_id: string;
  flow_name: string;
  revision: number;
  plan_digest: string;
  preview?: ReviewTemplate;
  samples?: AccessSample[];
  target?: {
    repository: string;
    number: string;
    head: string;
    branch: string;
  } | null;
  cause: { category: string | null; message: string | null };
  changes: {
    field: keyof RepairChanges;
    label: string;
    before: string | null;
    after: string;
  }[];
  trigger: {
    source?: string | null;
    event_type?: string | null;
    project_id?: string | null;
    triggered_by?: string | null;
  };
  estimated_cost: number | null;
  cost_basis: string;
  effects: string[];
  can_save: boolean;
  can_retry: boolean;
  blockers: string[];
  previous: RepairReceipt[];
};

export type RepairReceipt = {
  request_id: string;
  execution_id: string;
  flow_id: string;
  state: 'applying' | 'save_failed' | 'saved' | 'retry_failed' | 'started';
  revision_before: number;
  revision_after: number | null;
  changed_fields: string[];
  child_execution_id: string | null;
  save_audit_id: string | null;
  retry_audit_id: string | null;
  error: string | null;
  created_at: string | null;
};

/** Apply timeout before the client reconciles by request id. */
export const REPAIR_TIMEOUT_MS = 20_000;

async function send<T>(
  path: string,
  init: RequestInit = {},
  signal?: AbortSignal
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}${path}`, {
    ...init,
    signal,
    headers: { 'Content-Type': 'application/json', ...(init.headers || {}) },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = (body as { detail?: unknown }).detail;
    const message =
      typeof detail === 'string'
        ? detail
        : detail &&
            typeof detail === 'object' &&
            'message' in detail &&
            typeof (detail as { message: unknown }).message === 'string'
          ? (detail as { message: string }).message
          : 'Request failed';
    throw new RepairApiError(response.status, message, detail);
  }
  return (await response.json()) as T;
}

export function previewRepair(
  executionId: string,
  changes: RepairChanges,
  check: CheckBranch = 'external',
  signal?: AbortSignal
): Promise<RepairPlan> {
  return send(
    `/flows/executions/${encodeURIComponent(executionId)}/repair-preview`,
    { method: 'POST', body: JSON.stringify({ changes, check }) },
    signal
  );
}

export function readRepair(
  executionId: string,
  requestId: string
): Promise<RepairReceipt> {
  return send(
    `/flows/executions/${encodeURIComponent(executionId)}/repairs/${encodeURIComponent(requestId)}`
  );
}

/**
 * Submit a confirmed plan once. On a timeout or network failure, read the
 * receipt by request id; when the server never saw the request, the same id
 * is safe to submit again.
 */
export async function applyRepair(
  executionId: string,
  plan: Pick<RepairPlan, 'plan_digest' | 'revision'>,
  changes: RepairChanges,
  requestId: string,
  timeoutMs = REPAIR_TIMEOUT_MS,
  check: CheckBranch = 'external'
): Promise<RepairReceipt> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await send<RepairReceipt>(
      `/flows/executions/${encodeURIComponent(executionId)}/repair`,
      {
        method: 'POST',
        body: JSON.stringify({
          request_id: requestId,
          plan_digest: plan.plan_digest,
          revision: plan.revision,
          changes,
          check,
        }),
      },
      controller.signal
    );
  } catch (error) {
    if (
      error instanceof RepairApiError &&
      error.status < 500 &&
      error.status !== 408
    )
      throw error;
    // Lost response: the server may have applied it. Ask before resubmitting.
    try {
      return await readRepair(executionId, requestId);
    } catch (read) {
      if (read instanceof RepairApiError && read.status === 404) {
        throw new RepairApiError(
          0,
          'No receipt yet. The request may still be in progress. Try again with the same request.',
          'absent'
        );
      }
      if (read instanceof RepairApiError && [401, 403].includes(read.status))
        throw read;
      throw new RepairApiError(
        0,
        'No answer from the server. Check this run before trying again.',
        null
      );
    }
  } finally {
    clearTimeout(timer);
  }
}

/** Hosted review setup. */
export type ReviewTrigger = 'opened' | 'updates';

export type ReviewerRef = {
  id: string | null;
  name: string | null;
  is_enabled?: boolean;
  events?: string[];
  hidden: boolean;
};

export type ReviewProject = {
  id: string;
  identifier?: string;
  tracker_id: string;
  name: string;
  organization: string;
  state: string;
  subscription?: string | null;
  delivered_at?: string | null;
};

export function reviewProjects(
  trackerId: string,
  search: string,
  cursor: number,
  preferred: string,
  signal?: AbortSignal
): Promise<{ items: ReviewProject[]; nextCursor: string | null }> {
  const params = new URLSearchParams({
    projects: 'true',
    tracker_id: trackerId,
    search,
    cursor: String(cursor),
    limit: '50',
    preferred,
  });
  return send('/work/trackers?' + params, {}, signal);
}

export function reviewProjectCount(
  trackerId: string,
  search: string,
  signal?: AbortSignal
): Promise<{ matched: number }> {
  const params = new URLSearchParams({
    projects: 'true',
    tracker_id: trackerId,
    search,
    count: 'true',
  });
  return send('/work/trackers?' + params, {}, signal);
}

export type ReviewCoverage = {
  preview?: ReviewTemplate;
  events: string[];
  preset_id: string;
  repositories: {
    project_id: string;
    name?: string;
    blocker?: string | null;
    plan_digest?: string;
    samples?: AccessSample[];
    state: 'uncovered' | 'covered' | 'partial' | 'paused' | 'unavailable';
    missing_events?: string[];
    reviewers?: ReviewerRef[];
    hidden_reviewers?: number;
  }[];
  estimate: {
    tier?: 'own_model' | 'own_repriced' | 'reference' | 'unavailable';
    sizes?: { small: number; typical: number; large: number } | null;
    reference_version?: string | null;
    /** Cached part of input behind the estimate; null when it counts none. */
    cached_share?: number | null;
    limit_usd?: number | null;
    rate?: AIModelPrice;
    low?: number | null;
    high?: number | null;
    currency?: string;
    attempts?: number;
    per_review: number | null;
    samples: number;
    basis: string;
  };
};

export type ReviewAttempt = {
  id: string;
  estimated_cost?: number | null;
  status: string;
  publication: string | null;
  start_time: string | null;
};

export type ReviewReceipts = {
  preview?: ReviewTemplate;
  delayed?: boolean;
  target_available?: boolean;
  repository?: string | null;
  flow_id: string;
  is_enabled: boolean;
  first_attempt: ReviewAttempt | null;
  latest_attempt: ReviewAttempt | null;
  latest_posted?: ReviewReceipts['first_posted'];
  first_posted: {
    estimated_cost?: number | null;
    execution_id: string;
    repository: string;
    pull_request: string;
    provider_review_id: string;
    review_url?: string | null;
    created_at: string | null;
  } | null;
};

export type ReviewerChoices = Record<string, ReviewCoverage['estimate'] | null>;

/** A missing ID is ineligible. A null value keeps an eligible model's price private. */
export function readReviewerChoices(
  tracker: string,
  ids: string[],
  signal: AbortSignal
): Promise<{ choices: ReviewerChoices }> {
  const params = new URLSearchParams({ tracker_id: tracker });
  for (const id of ids) params.append('candidate_id', id);
  return send(`/flows/review-setup/coverage?${params}`, {}, signal);
}

export function readReviewCoverage(
  trackerId: string,
  projectIds: string[],
  trigger: ReviewTrigger,
  modelId: string,
  signal?: AbortSignal
): Promise<ReviewCoverage> {
  const params = new URLSearchParams({
    tracker_id: trackerId,
    trigger,
    ai_model_id: modelId,
  });
  for (const id of projectIds) params.append('project_id', id);
  return send(`/flows/review-setup/coverage?${params}`, {}, signal);
}

export function enableReview(body: {
  request_id: string;
  tracker_id: string;
  project_id: string;
  ai_model_id: string;
  trigger: ReviewTrigger;
  rights_confirmed: boolean;
  plan_digest: string;
}): Promise<{ state: 'created' | 'existing'; flow_id: string }> {
  return send('/flows/review-setup/enable', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function readReviewReceipts(
  flowId: string,
  signal?: AbortSignal
): Promise<ReviewReceipts> {
  return send(
    `/flows/review-setup/receipts?flow_id=${encodeURIComponent(flowId)}`,
    {},
    signal
  );
}

export type ReviewCost = {
  summary?: {
    per_run: import('./pull-request-cost').Average;
    per_review?: import('./pull-request-cost').Average;
  };
  backfilling?: boolean;
  days: number;
  cost: number | null;
  priced_cases?: number;
  unmetered_cases?: number;
  unpriced_cases?: number;
  posts_truncated?: boolean;
  attempts: number;
  posted: number;
  unpriced_requests: number;
  complete: boolean;
  per_review: number | null;
  first_posted: PostedRef | null;
  latest_posted: PostedRef | null;
  /** Present when the read named a time zone. */
  timezone?: string;
  since?: string;
  until?: string;
  daily?: ReviewCostDay[];
};

/** One local calendar day with at least one attempt. */
export type ReviewCostDay = {
  day: string;
  attempts: number;
  cost: number | null;
  unpriced_cases: number;
  unmetered_cases: number;
};

type PostedRef = {
  execution_id: string;
  repository: string | null;
  pull_request: string | null;
  created_at: string | null;
};

export function readReviewCost(
  flowId: string,
  days = 30,
  signal?: AbortSignal,
  timezone?: string
): Promise<ReviewCost> {
  const zone = timezone ? `&tz=${encodeURIComponent(timezone)}` : '';
  return send(
    `/flows/${encodeURIComponent(flowId)}/review-cost?days=${days}${zone}`,
    {},
    signal
  );
}

/** A new random id for one confirmed plan or one repository's enable. */
export function newRequestId(): string {
  return crypto.randomUUID();
}
