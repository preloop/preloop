import { consoleHref } from '../console-route-aliases';
/**
 * What a flow execution offers, by run status.
 *
 * The list and the execution page each carried their own copy of the retry
 * predicate and their own labels ("Retry run" against "Retry"), and the list
 * offered Open session on runs that never had one, which lands on a search
 * with no results.
 */
import { confirmDialog } from '../components/confirm-dialog';
import type { ResourceAction } from '../components/resource-actions';
import { RUNNING_STATUSES } from '../utils/execution';
import {
  failureCategoryLabel,
  runCause,
  failureCategoryTooltip,
} from '../utils/failure-category';
import { flowDetailUrl } from './flow-actions';
import { defineActions, type ActionContext } from './registry';

/**
 * Statuses the stop command accepts.
 *
 * The same four `POST /flows/executions/{id}/command` treats as stoppable,
 * including PENDING: a run that is queued and has no runtime yet is exactly
 * the one an operator wants to call off, and the backend completes that stop
 * durably (`cancel_unstarted_stop`), so it can never be claimed later.
 */
export const STOPPABLE_EXECUTION_STATUSES: ReadonlySet<string> =
  RUNNING_STATUSES;

/** Statuses the retry endpoint accepts. */
export const RETRYABLE_EXECUTION_STATUSES = new Set([
  'SUCCEEDED',
  'COMPLETED',
  'FAILED',
  'ERROR',
  'STOPPED',
  'TIMEOUT',
  'TIMED_OUT',
  'ABORTED',
  'CANCELLED',
  'CANCELED',
  'SKIPPED',
]);

export type ExecutionRetryKind = 'ordinary' | 'manual_repair' | 'blocked';

export interface FlowExecutionActionResource {
  id: string;
  status: string;
  agent_type?: string | null;
  /** Set once the run opened a runtime session worth linking to. */
  agent_session_reference?: string | null;
  flow_id?: string | null;
  runtime_session_id?: string | null;
  trigger_event_details?: Record<string, unknown> | null;
  resume_of?: string | null;
  retry_kind?: ExecutionRetryKind | null;
  repair_stop_reason?: string | null;
  result?: unknown;
  park_resume_of?: string | null;
}

export interface FlowExecutionActionContext extends ActionContext {
  busy?: boolean;
  /** Offered on a list row, where the execution page is somewhere else. */
  includeOpen?: boolean;
  /** Offered on the execution page, which knows which flow it belongs to. */
  includeViewFlow?: boolean;
  readOnlyReview?: boolean;
  canExecute?: boolean;
  missingFlow?: boolean;
  /**
   * Where "Open session" goes. The execution page sends the operator to the
   * session record in the sessions list; a list row sends them to the run's
   * own transcript, which is the same conversation one page closer.
   */
  sessionHref?: (execution: FlowExecutionActionResource) => string;
  onCancel?: (execution: FlowExecutionActionResource) => void;
  onRetry?: (execution: FlowExecutionActionResource) => void;
}

export function isExecutionRunning(
  execution: FlowExecutionActionResource
): boolean {
  return RUNNING_STATUSES.has(execution.status);
}

/** Whether the stop command will act on this run. */
export function canStopExecution(
  execution: FlowExecutionActionResource
): boolean {
  return STOPPABLE_EXECUTION_STATUSES.has(execution.status);
}

/**
 * The one confirmation asked before a run is stopped.
 *
 * Stopping destroys work in progress and cannot be undone from the console,
 * so every surface that offers it asks the same question in the same words.
 */
export function confirmStopExecution(
  execution: { flow_name?: string | null },
  signal?: AbortSignal
): Promise<boolean> {
  return confirmDialog({
    signal,
    title: 'Cancel run',
    message: `Stop the run of "${execution.flow_name || 'this flow'}"?`,
    detail:
      'The agent stops where it is. Work already done is kept in the run, but the run does not finish, and it cannot be resumed \u2014 only retried from the start.',
    confirmLabel: 'Cancel run',
    cancelLabel: 'Keep running',
    variant: 'danger',
  });
}

/**
 * Confirmation asked before a run is retried.
 *
 * States the model and harness the retry will use (re-resolved from current flow).
 */
export interface RetryConfirmOptions {
  manualRepair?: boolean;
  status?: string;
  flow_name?: string | null;
  agent_type?: string | null;
  model_name?: string | null;
  /** The failed run's stored category, to warn when a retry cannot help. */
  failure_category?: string | null;
  /** Names the exact limit when one stopped the run. */
  failure_cause?: string | null;
}

/**
 * Failures a plain retry repeats exactly: a credential, a billing account or
 * a model setting has to change first. The confirmation says so instead of
 * implying another attempt might work.
 */
export const NON_TRANSIENT_FAILURE_CATEGORIES: ReadonlySet<string> = new Set([
  'repository_access',
  'model_auth',
  'provider_billing',
  'model_config',
  'hook_binding_invalid',
]);

/** The body of the retry confirmation. */
export function retryConfirmDetail(options: RetryConfirmOptions): string {
  if (options.manualRepair) {
    return 'Retry once on the same pull request if the commit is unchanged and feedback still applies. This uses the normal spending limits and leaves automatic turns unchanged.';
  }
  if (executionSucceeded(options.status)) {
    return 'This will run the flow again on the same trigger. It may post its results again, such as a second review or comment.';
  }
  const harness = options.agent_type || 'default harness';
  const model = options.model_name || 'default model';
  const base = `The retry will run with ${harness} using ${model}, re-resolved from the current flow definition. It may post its results again, such as a second review or comment.`;
  const category = (options.failure_category || '').trim().toLowerCase();
  if (!NON_TRANSIENT_FAILURE_CATEGORIES.has(category)) return base;
  const cause = runCause(options);
  return `${base} This run failed with "${failureCategoryLabel(
    cause
  )}", which a retry repeats until the cause is fixed: ${failureCategoryTooltip(
    cause
  )}`;
}

export function confirmRetryExecution(
  options: RetryConfirmOptions,
  signal?: AbortSignal
): Promise<boolean> {
  const label = retryLabel(options.status);
  return confirmDialog({
    signal,
    title: label,
    message: executionSucceeded(options.status)
      ? `Run "${options.flow_name || 'this flow'}" again?`
      : `Retry the run of "${options.flow_name || 'this flow'}"?`,
    detail: retryConfirmDetail(options),
    confirmLabel: label,
    cancelLabel: 'Cancel',
    variant: 'primary',
  });
}

function retryLabel(status?: string): string {
  return executionSucceeded(status) ? 'Run again' : 'Retry run';
}

function executionSucceeded(status?: string): boolean {
  return status === 'SUCCEEDED' || status === 'COMPLETED';
}

/** The list projects the harness, while a detailed run also has its reviewed revision. */
function isCodeExecution(execution: FlowExecutionActionResource): boolean {
  const revision = execution.trigger_event_details?._code_flow_revision;
  return (
    execution.agent_type === 'mcp_code' ||
    (typeof revision === 'number' &&
      Number.isSafeInteger(revision) &&
      revision > 0)
  );
}

export function executionFlowUrl(
  execution: FlowExecutionActionResource
): string {
  return flowDetailUrl({
    id: execution.flow_id || '',
    agent_type: isCodeExecution(execution) ? 'mcp_code' : undefined,
  });
}

export function canRetryExecution(
  execution: FlowExecutionActionResource,
  readOnlyReview?: boolean
): boolean {
  return !retryUnavailableReason(execution, readOnlyReview);
}

/** A stopped repair is an offer to recheck, never permission to replay. */
export function isManualRepair(
  execution?: FlowExecutionActionResource | null
): boolean {
  if (!execution || !['FAILED', 'TIMED_OUT'].includes(execution.status))
    return false;
  const details = execution.trigger_event_details;
  const resume = details?._resume;
  const continuation = (
    execution.result as {
      continuation?: {
        stop_reason?: string;
        state?: string;
        thread_id?: string;
      };
    } | null
  )?.continuation;
  const reason = details
    ? continuation?.stop_reason
    : execution.repair_stop_reason;
  if (reason !== 'repair_runtime_failed' && reason !== 'turn_budget_exhausted')
    return false;
  // Lightweight rows carry a server classification. A resume link alone
  // could also point to a conversation.
  if (!details) return execution.retry_kind === 'manual_repair';
  return !!(
    details.type === 'implementation_feedback' &&
    resume &&
    typeof resume === 'object' &&
    'thread_id' in resume &&
    resume.thread_id &&
    continuation?.state === 'stopped' &&
    continuation.thread_id === resume.thread_id &&
    (!execution.retry_kind || execution.retry_kind === 'manual_repair')
  );
}

/** Only follow a new attempt of this run, even after a late response. */
export function retryChildId(
  run: FlowExecutionActionResource,
  result: {
    id?: string;
    flow_id?: string;
    retry_of_execution_id?: string;
  } | null
): string | undefined {
  const id = result?.id;
  if (
    typeof id !== 'string' ||
    !id.trim() ||
    id.trim() !== id ||
    id === '.' ||
    id === '..' ||
    id === run.id ||
    (result?.flow_id != null && result.flow_id !== run.flow_id) ||
    (result?.retry_of_execution_id != null &&
      result.retry_of_execution_id !== run.id)
  )
    return undefined;
  return encodeURIComponent(id);
}

export function retryUnavailableReason(
  execution: FlowExecutionActionResource,
  readOnlyReview?: boolean
): string | undefined {
  if (isCodeExecution(execution)) {
    return 'Start a new run from the reviewed Code Mode flow.';
  }
  if (!RETRYABLE_EXECUTION_STATUSES.has(execution.status)) {
    return execution.status.startsWith('WAITING_')
      ? 'This execution is waiting. Let it finish before retrying.'
      : 'This execution is still running.';
  }
  const resume = execution.trigger_event_details?._resume;
  const repair = isManualRepair(execution);
  if (!repair && resume && typeof resume === 'object') {
    if ('thread_id' in resume && resume.thread_id) {
      return 'The review and CI controller owns this continuation. Open the publishing execution and use its follow-up preview.';
    }
    if ('resume_root' in resume && resume.resume_root) {
      return 'This run continued a conversation. Open the conversation and send your request there again.';
    }
  }
  if (!repair && execution.resume_of) {
    return 'This run continued an earlier execution. Open its conversation or the publishing run’s follow-up preview.';
  }
  if (
    execution.park_resume_of ||
    ['_answers', '_children'].some((key) => {
      const park = execution.trigger_event_details?.[key];
      return (
        park &&
        typeof park === 'object' &&
        'resumed_from_execution_id' in park &&
        park.resumed_from_execution_id
      );
    })
  ) {
    return 'This run continued a paused execution using its saved decision or child results. Run the original execution again to start fresh.';
  }
  if (
    !repair &&
    (execution.retry_kind === 'blocked' ||
      execution.retry_kind === 'manual_repair' ||
      execution.trigger_event_details?.type === 'implementation_feedback')
  )
    return 'This continuation cannot be retried as a standalone run.';
  if (readOnlyReview) {
    return 'This read-only review requires its restricted CI identity or a new event from its configured tracker.';
  }
  return undefined;
}

export function executionDetailUrl(
  execution: FlowExecutionActionResource
): string {
  return consoleHref(
    `/console/flows/executions/${encodeURIComponent(execution.id)}`
  );
}

/** Control command references are not runtime session ids. */
function executionSessionId(
  execution: FlowExecutionActionResource
): string | null {
  const binding = execution.trigger_event_details?._agent_control;
  const session =
    binding && typeof binding === 'object'
      ? (binding as Record<string, unknown>).history_session_id ||
        (binding as Record<string, unknown>).runtime_session_id
      : null;
  return (
    execution.runtime_session_id ||
    (typeof session === 'string' ? session : null)
  );
}

export function executionSessionUrl(
  execution: FlowExecutionActionResource
): string | undefined {
  const id = executionSessionId(execution);
  return id
    ? consoleHref(
        `/console/runtime-sessions?sessionId=${encodeURIComponent(id)}`
      )
    : undefined;
}

export function flowExecutionActions(
  execution: FlowExecutionActionResource,
  ctx: FlowExecutionActionContext = {}
): ResourceAction[] {
  const busy = ctx.busy === true;
  const retryReason =
    ctx.canExecute === false
      ? 'You need permission to execute flows.'
      : (retryUnavailableReason(execution, ctx.readOnlyReview) ??
        (ctx.missingFlow
          ? 'Wait for the flow details or reload the page.'
          : undefined));
  return defineActions(
    execution,
    [
      ctx.includeOpen
        ? {
            id: 'open',
            label: 'Open',
            icon: 'box-arrow-up-right',
            href: executionDetailUrl(execution),
          }
        : null,
      {
        id: 'retry',
        permission: 'execute_flows',
        label: retryLabel(execution.status),
        icon: 'arrow-repeat',
        loading: busy,
        available: () => !busy && !retryReason,
        visibleWhenUnavailable: !isCodeExecution(execution),
        unavailableTooltip: retryReason,
        onClick: ctx.onRetry ? () => ctx.onRetry!(execution) : undefined,
      },
      {
        id: 'open-session',
        label: 'Open session',
        icon: 'chat-left-text',
        available: (item) =>
          ctx.sessionHref
            ? Boolean(item.agent_session_reference)
            : Boolean(executionSessionId(item)),
        href: ctx.sessionHref
          ? ctx.sessionHref(execution)
          : executionSessionUrl(execution),
      },
      ctx.includeViewFlow
        ? {
            id: 'view-flow',
            label: 'View flow',
            icon: 'diagram-3',
            available: (item) => Boolean(item.flow_id),
            href: executionFlowUrl(execution),
          }
        : null,
      // Stopping a run destroys work in progress, so it is destructive and
      // sits apart from the everyday actions.
      {
        id: 'cancel',
        label: 'Cancel run',
        icon: 'x-circle',
        variant: 'danger',
        outline: true,
        separated: true,
        available: canStopExecution,
        onClick: ctx.onCancel ? () => ctx.onCancel!(execution) : undefined,
      },
    ],
    ctx
  );
}
