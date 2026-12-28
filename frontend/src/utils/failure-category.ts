import { html, nothing, TemplateResult } from 'lit';

/**
 * One flow's failed runs of the last 7 days, the window the Inbox counts.
 * With a cause, exactly the runs of that Inbox item. Runs opens the one
 * group such a link names, so the rows are on show on arrival.
 */
export function failedRunsHref(flowId: string, cause = ''): string {
  const params = new URLSearchParams({
    group: cause ? 'cause' : 'flow',
    status: 'failed',
    range: '7d',
    flow_id: flowId,
  });
  if (cause) params.set('cause', cause);
  return `/console/runs?${params}`;
}

/**
 * Why a flow run failed, in one word the console can group by.
 *
 * The backend derives `failure_category` once, at failure time, from the
 * raising code, the shape of the message and the executor's own analysis of
 * the logs (issue #361), and stores one of a closed vocabulary. The console
 * never re-derives it from `error_message`: a heuristic in the browser and a
 * heuristic on the server would disagree, and only one of them is stored.
 *
 * Every surface that lists a failed run shows the same chip from here, so
 * "runner conflict" means the same thing on the executions table, the run
 * page, the attention evidence and the feed.
 */

interface FailureCategoryMeta {
  /** Lower case, for a sentence: "3 model transient, 2 no confirmation". */
  label: string;
  /** One line saying what actually happened, shown as the chip's tooltip. */
  tooltip: string;
}

/**
 * The vocabulary as the server writes it. Order is the order a summary lists
 * them in when counts tie: infrastructure first, then the model, then the
 * agent's own work, then the two states that are nobody's fault.
 */
export const FAILURE_CATEGORY_META: Record<string, FailureCategoryMeta> = {
  runner_unavailable: {
    label: 'no runner available',
    tooltip:
      'No eligible runner picked up the execution before its queue wait ended. Check the pool and runner availability.',
  },
  ci_authorization: {
    label: 'ci authorization denied',
    tooltip: 'The CI credential was not authorized for this flow or review.',
  },
  flow_config: {
    label: 'flow configuration',
    tooltip:
      'The flow configuration cannot run. Correct the settings shown in the error before running again.',
  },
  agent_tool_loop: {
    label: 'repeated tool loop',
    tooltip:
      'The agent repeated identical tool calls without progress, so the run stopped. The execution message names the tool and repeat count.',
  },
  agent_reported_failure: {
    label: 'agent reported failure',
    tooltip:
      'The result document says the work could not complete, even if the agent exited successfully.',
  },
  orchestrator_error: {
    label: 'flow controller error',
    tooltip:
      'The flow controller caught an unexpected failure. See the execution message for details.',
  },
  execution_error: {
    label: 'execution error',
    tooltip:
      'A failure was recorded while saving the execution. See the execution message for details.',
  },
  model_policy: {
    label: 'provider policy refusal',
    tooltip:
      'The model provider refused this request under its safety or content policy. Retrying the same request will not help.',
  },
  runner_conflict: {
    label: 'runner conflict',
    tooltip:
      'The runner could not start the agent because a job of the same name was still there.',
  },
  runner_error: {
    label: 'runner error',
    tooltip:
      'The runner could not start the agent at all, so nothing of this run ran.',
  },
  launch_payload_too_large: {
    label: 'setup too large',
    tooltip:
      'The run could not start because its setup exceeded a runner size limit. The execution shows the size and limit.',
  },
  model_transient: {
    label: 'model transient',
    tooltip:
      'A model call returned a server error, the stream dropped, or the provider throttled the call. The same run usually works on a retry.',
  },
  model_auth: {
    label: 'model auth',
    tooltip:
      'A model request was rejected because its credentials were invalid. Earlier requests in the run may have succeeded.',
  },
  provider_billing: {
    label: 'provider billing',
    tooltip:
      'The provider refused the call: billing or quota. Retry after the account is topped up.',
  },
  budget_exceeded: {
    label: 'budget exceeded',
    tooltip:
      'The run reached a limit set for it or a budget. The error on the run names which one.',
  },
  default_limit_reached: {
    label: 'default limit reached',
    tooltip:
      'The run reached a default turn, token or spend limit the flow did not set. Set one under Advanced limits when you edit the flow.',
  },
  repeated_upstream_failure: {
    label: 'repeated upstream failure',
    tooltip:
      'The same model call kept failing the same way, so the gateway stopped the run instead of retrying it. Fix the key, model or provider first.',
  },
  /**
   * Superseded by `provider_billing`, which the server writes now. Kept so
   * runs classified before it still read as something.
   */
  model_quota: {
    label: 'model quota',
    tooltip: 'The provider refused the call on quota or spending limits.',
  },
  model_config: {
    label: 'model config',
    tooltip:
      'The provider rejected the shape of the request, such as a parameter this model does not support.',
  },
  no_confirmation: {
    label: 'no confirmation',
    tooltip:
      'The agent exited cleanly but never signalled that it had finished, so Preloop cannot say the work is done.',
  },
  context_truncated_suspected: {
    label: 'context truncation suspected',
    tooltip:
      "The request exceeds the registered model window, or reported input suggests the model server discarded prompt context. Raise the server's context window or choose a model with a larger one.",
  },
  agent_no_progress: {
    label: 'agent no progress',
    tooltip:
      'The agent read and planned but never changed a file, so the run ended with nothing to show for the tokens it spent.',
  },
  publication_missing: {
    label: 'no pull request',
    tooltip:
      'The flow was set to open a pull request, but the run ended without one: nothing was pushed or the request did not complete.',
  },
  publication_failed: {
    label: 'push refused',
    tooltip:
      "The agent committed its work, but the code host refused the push, for example a GitHub App without the Workflows permission and a change under .github/workflows/. The execution's message names the missing permission; the commit is kept in the evidence pack for republishing.",
  },
  result_schema_invalid: {
    label: 'result schema invalid',
    tooltip:
      'The agent finished, but its result.json does not match the result schema set on this flow, so the result is not usable. The errors are listed on the execution.',
  },
  result_selection_failed: {
    label: 'result selection failed',
    tooltip:
      "The agent finished and its answer arrived, but Preloop could not select the run's result from it. This is a Preloop failure, not the model's or the agent's.",
  },
  repository_access: {
    label: 'repository access',
    tooltip:
      "Git could not clone the flow's repository: the remote refused the tracker's credential or does not show the repository to it. Update the tracker token; a retry fails the same way until then.",
  },
  review_binding_mismatch: {
    label: 'review not bound',
    tooltip:
      'The review result names a commit or diff other than the one Preloop admitted and checked out, so its verdict is not recorded or posted.',
  },
  review_degenerate: {
    label: 'review has no substance',
    tooltip:
      'The review contains only minimal text without a usable conclusion or findings, so its verdict is not recorded or posted.',
  },
  review_not_posted: {
    label: 'review not posted',
    tooltip:
      'The review ran, but Preloop found no review from this run on the pull request. Check that its tracker sign-in may post reviews, then run it again.',
  },
  review_not_inspected: {
    label: 'review not inspected',
    tooltip:
      'No successful command read the bound diff or a changed file, so the review verdict is not recorded or posted.',
  },
  tool_error: {
    label: 'tool error',
    tooltip: 'A command the agent ran in its own workspace exited non-zero.',
  },
  agent_error: {
    label: 'agent error',
    tooltip: 'The agent process itself ended with an error.',
  },
  model_stream_idle: {
    label: 'model stream idle',
    tooltip:
      'The run reached its time limit and the logs showed a silent model stream or a recorded call exceeded the stream idle bound. See the execution message for the details and what to change.',
  },
  approval_denied: {
    label: 'approval denied',
    tooltip:
      'A command needed approval, the run paused, and the request was refused. The run stopped instead of going on without it.',
  },
  approval_timeout: {
    label: 'approval timeout',
    tooltip:
      'A command needed approval and nobody decided within the approval window, so the run stopped.',
  },
  approval_unavailable: {
    label: 'approval unavailable',
    tooltip:
      'A deny or approval rule applies to native commands, and this run could not install the Preloop command hook that enforces it. Check the run log for the setup line, or change the rule.',
  },
  hook_binding_invalid: {
    label: 'hook binding invalid',
    tooltip:
      'The credential the Preloop command hook would use was refused by the permission check, so the run stopped before the agent started. No model calls were made.',
  },
  resume_failed: {
    label: 'resume failed',
    tooltip:
      'The run paused for a decision or for its child runs, and the run that should have continued it failed. Open the linked resume run for the cause.',
  },
  gateway_bypassed: {
    label: 'gateway bypassed',
    tooltip:
      'The private runner CLI produced model output without going through the Preloop gateway, so the run was not governed or metered. Keep the CLI configuration Preloop onboarding wrote.',
  },
  timeout: {
    label: 'timeout',
    tooltip: 'The run reached its time limit and was stopped.',
  },
  cancelled: {
    label: 'cancelled',
    tooltip: 'Somebody stopped this run before it finished.',
  },
  unknown: {
    label: 'unknown',
    tooltip:
      'Preloop could not tell why this run failed. The error and the run log below show what happened.',
  },
};

/** The order a breakdown lists equal counts in. */
export const FAILURE_CATEGORY_ORDER: string[] = Object.keys(
  FAILURE_CATEGORY_META
);

/** The exact cause behind a category, as the server names it in a cause filter. */
const EXACT_CAUSE_LABELS: Record<string, string> = {
  limit_turns: 'turn limit reached',
  limit_tokens: 'token limit reached',
  limit_spend: 'spending limit per run reached',
  limit_hosted: 'built-in model allowance used',
  limit_unpriced: 'budget needs a model price',
  limit_budget: 'budget reached',
  limit_unknown: 'a limit was reached, not recorded which',
  provider_rate_limit: 'provider rate limit',
  out_of_memory: 'out of memory',
};

/** What each cause means, for the chip's tooltip. */
const EXACT_CAUSE_TOOLTIPS: Record<string, string> = {
  limit_turns:
    'The run used every model call it was allowed. Raise "Maximum model calls per run" on the flow, or shorten the task.',
  limit_tokens:
    'The run used every token it was allowed. Raise "Maximum tokens per run" on the flow, or shorten the task.',
  limit_spend:
    'The run spent all it was allowed. Raise "Spend limit per run" on the flow, or use a cheaper model.',
  limit_hosted:
    'The account used its allowance for built-in models. The run names the renewal date and how to continue.',
  limit_unpriced:
    'A budget applies and the model has no price, so the request was refused. Set a price for the model.',
  limit_budget:
    'A budget was reached. Runs start again when it is raised or its period ends.',
  limit_unknown:
    'A limit stopped this run, and the run did not record which one. Its last calls may show it.',
  provider_rate_limit:
    'The model provider refused calls because of its own rate limit. The same run may work later.',
  out_of_memory:
    'The agent program and the commands it started needed more memory than there was. If the flow runs tests or builds, run fewer at once or split the work. The error on the run says more.',
};

/**
 * The cause every list and page names. The server refines the stored
 * category by the limit its refusal states; an older one sends no cause.
 */
export function runCause(run: {
  failure_cause?: string | null;
  failure_category?: string | null;
}): string | null {
  return run.failure_cause || run.failure_category || null;
}

function normalize(value: string | null | undefined): string {
  return (value || '').trim().toLowerCase();
}

/**
 * The category as a phrase. A value the console has never seen is humanised
 * rather than dropped: the vocabulary grows on the server, and a console that
 * silently hides what it does not recognise is a console that stops being a
 * record (same rule as unknown audit event types).
 */
export function failureCategoryLabel(value: string | null | undefined): string {
  const key = normalize(value);
  if (!key) return '';
  const known = FAILURE_CATEGORY_META[key];
  if (known) return known.label;
  if (EXACT_CAUSE_LABELS[key]) return EXACT_CAUSE_LABELS[key];
  return key.replace(/[_\s]+/g, ' ');
}

/** Sentence case, for a chip that sits beside "Failed". */
export function failureCategoryChipLabel(
  value: string | null | undefined
): string {
  const label = failureCategoryLabel(value);
  if (!label) return '';
  return label.charAt(0).toUpperCase() + label.slice(1);
}

/**
 * The `model_transient` line without its retry promise.
 *
 * Servers older than `provider_billing` filed HTTP 402 "Insufficient
 * Balance" under `model_transient`, whose tooltip says the run "usually works
 * on a retry". When the page it is shown on holds the gateway calls, and
 * those calls came back 4xx, the console can see that the promise is false,
 * so it stops making it rather than contradicting the evidence beside it.
 */
const MODEL_TRANSIENT_NO_RETRY_TOOLTIP =
  'The provider dropped the stream or refused the call. The gateway calls on this run came back 4xx, so a retry may fail the same way.';

/** The one line under the pointer. Unknown values say only what they are. */
export function failureCategoryTooltip(
  value: string | null | undefined,
  options: { retryDoubtful?: boolean } = {}
): string {
  const key = normalize(value);
  if (!key) return '';
  if (key === 'model_transient' && options.retryDoubtful) {
    return MODEL_TRANSIENT_NO_RETRY_TOOLTIP;
  }
  const known = FAILURE_CATEGORY_META[key];
  if (known) return known.tooltip;
  if (EXACT_CAUSE_TOOLTIPS[key]) return EXACT_CAUSE_TOOLTIPS[key];
  return `This run failed with the category ${failureCategoryLabel(
    key
  )}, which this console does not have a description for yet.`;
}

/**
 * The chip itself: the soft neutral recipe every other state chip uses, never
 * a colour of its own. Red already lives in the status pill this sits after,
 * and a second red object beside it would state the same failure twice.
 *
 * Returns `nothing` when the field is absent, which is what a server older
 * than #361 sends and what every non-failed run carries.
 */
export function renderFailureCategoryChip(
  value: string | null | undefined,
  options: { tooltip?: boolean; retryDoubtful?: boolean } = {}
): TemplateResult | typeof nothing {
  const key = normalize(value);
  if (!key) return nothing;
  const chip = html`<sl-badge
    class="chip failure-category-chip"
    pill
    variant="neutral"
    data-failure-category=${key}
    >${failureCategoryChipLabel(key)}</sl-badge
  >`;
  if (options.tooltip === false) {
    return chip;
  }
  return html`<sl-tooltip
    content=${failureCategoryTooltip(key, {
      retryDoubtful: options.retryDoubtful,
    })}
    hoist
    >${chip}</sl-tooltip
  >`;
}

/** How many runs failed each way, most common first. */
export function failureCategoryCounts(
  values: Array<string | null | undefined>
): Array<{ category: string; count: number }> {
  const counts = new Map<string, number>();
  for (const value of values) {
    const key = normalize(value);
    if (!key) continue;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return Array.from(counts.entries())
    .map(([category, count]) => ({ category, count }))
    .sort((left, right) => {
      if (right.count !== left.count) return right.count - left.count;
      const leftRank = FAILURE_CATEGORY_ORDER.indexOf(left.category);
      const rightRank = FAILURE_CATEGORY_ORDER.indexOf(right.category);
      return (
        (leftRank === -1 ? Number.MAX_SAFE_INTEGER : leftRank) -
        (rightRank === -1 ? Number.MAX_SAFE_INTEGER : rightRank)
      );
    });
}

/**
 * "3 model transient, 2 no confirmation" - what a count of failures is
 * actually made of. Empty when nothing carries a category, so the sentence
 * that uses it degrades to the plain count.
 */
export function failureCategoryBreakdown(
  values: Array<string | null | undefined>
): string {
  return failureCategoryCounts(values)
    .map(({ category, count }) => `${count} ${failureCategoryLabel(category)}`)
    .join(', ');
}

/** Stored review outcomes, which the server keeps as stable codes. */
const REVIEW_NOT_POSTED: Record<string, string> = {
  no_receipt:
    'The run finished without posting its review on the pull request.',
  receipt_for_other_pull_request:
    'The run posted its review on a different pull request.',
  receipt_for_other_head:
    'The run posted its review on an older version of the pull request.',
  receipt_unavailable: 'Preloop could not confirm that the review was posted.',
  receipt_lookup_failed:
    'Preloop could not confirm that the review was posted.',
  trigger_head_missing:
    'The event did not say which version to review, so the review could not be confirmed.',
};

/** Say a stored code in words. Any other message stays as it is. */
export function plainFailure(message: string): string {
  const code = /^review_publication_incomplete:\s*(\w+)\s*$/.exec(message);
  return code
    ? (REVIEW_NOT_POSTED[code[1]] ?? 'The review was not posted.')
    : message;
}
