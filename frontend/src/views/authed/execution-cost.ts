import type {
  DeliveryReportDocument,
  DeliveryReportRow,
} from '../../delivery-reports-api';

interface PricedRun {
  cost_withheld?: boolean;
  result?: unknown;
  trigger_event_details?: Record<string, unknown> | null;
  resolved_input_prompt?: string;
  estimated_cost?: number | null;
  resume_totals?: { estimated_cost: number | null } | null;
}

/** Older servers may supply amounts. A server refusal always wins. */
export function visibleExecution<T extends PricedRun>(
  row: T,
  allowed: boolean
): T {
  if (allowed && !row.cost_withheld) return row;
  const details = row.trigger_event_details;
  const table = details?._children_prompt;
  const projected = {
    ...row,
    cost_withheld: true,
    estimated_cost: null,
    cost_priced_at: null,
    cost_is_partial: false,
    total_tokens: null,
    token_usage: null,
    resume_totals: null,
  };
  if (row.result != null) projected.result = withoutResultCost(row.result);
  if (details && (details._stop_coverage || details._children)) {
    const clean = { ...details };
    if (details._stop_coverage)
      clean._stop_coverage = withoutUsage(details._stop_coverage);
    if (details._children) {
      delete clean._children_prompt;
      if (typeof table === 'string' && table && row.resolved_input_prompt) {
        projected.resolved_input_prompt = row.resolved_input_prompt.replace(
          table.slice(0, 8000),
          '[Child usage withheld]'
        );
      }
      const payload = details.payload as Record<string, unknown> | undefined;
      if (payload?.children && typeof payload.children === 'object') {
        clean.payload = {
          ...payload,
          children: Object.fromEntries(
            Object.entries(payload.children).map(([id, child]) => [
              id,
              child?.metadata
                ? { ...child, metadata: withoutUsage(child.metadata) }
                : child,
            ])
          ),
        };
      }
    }
    projected.trigger_event_details = clean;
  }
  return projected;
}

const usageKeys = new Set([
  'estimated_cost',
  'cost',
  'cost_details',
  'api_equivalent_cost',
  'premium_requests',
  'token_metadata',
  'lifetime_cost',
  'lifetime_estimated_cost',
  'budget',
  'budget_used',
  'budget_limit',
  'budget_remaining',
  'total_estimated_cost',
  'unpriced_requests',
  'cost_priced_at',
  'cost_is_partial',
  'pricing_available',
  'has_pricing',
  'preloop.ai/cost',
  'preloop.ai/tokens',
  'usage',
  'token_usage',
  'usage_metadata',
  'usage_details',
  'usageMetadata',
  'usage_warnings',
  'resume_totals',
]);
const envelopes = new Set([
  'stream_events',
  'response',
  'choices',
  'execution_limits',
  'limits',
  'limit_sources',
  'limit_status',
  'result',
  'message',
  'delta',
  'data',
  'children',
  '_stop_coverage',
]);

// Keep the artifact projection in sync with execution_visibility. An
// application's invoice and budget are not provider usage.
const tokenFields = new Set([
  'tokens',
  'input_tokens',
  'output_tokens',
  'completion_tokens',
  'prompt_tokens',
  'total_tokens',
  'unpriced_tokens',
  'cache_read_tokens',
  'cache_creation_tokens',
  'cache_read_input_tokens',
  'cache_creation_input_tokens',
  'cache_miss_input_tokens_reported',
  'cache_write_tokens',
  'cache_miss_tokens',
  'cache_miss_input_tokens',
  'cached_input_tokens',
  'cached_prompt_tokens',
  'uncached_input_tokens',
  'uncached_prompt_tokens',
  'prompt_cache_hit_tokens',
  'prompt_cache_miss_tokens',
  'audio_tokens',
  'image_tokens',
  'vision_tokens',
  'cached_tokens',
  'reasoning_tokens',
  'prompt_tokens_details',
  'completion_tokens_details',
  'input_tokens_details',
  'output_tokens_details',
  'promptTokenCount',
  'candidatesTokenCount',
  'totalTokenCount',
  'cachedContentTokenCount',
  'thoughtsTokenCount',
]);
const resultMetering = new Set([
  ...usageKeys,
  ...tokenFields,
  'cost_usd',
  'total_cost_usd',
  'estimated_cost_usd',
  'total_estimated_cost_usd',
  'api_equivalent_cost_usd',
  'own_cost_usd',
  'tree_cost_usd',
  'lifetime_cost_usd',
  'lifetime_estimated_cost_usd',
]);
resultMetering.delete('budget');
resultMetering.delete('usage');
const limitFields = new Set([
  'budget',
  'execution_limits',
  'limits',
  'limit_sources',
  'limit_status',
]);
const budgetAmounts = new Set([
  'max_usd',
  'limit_usd',
  'max_cost_usd',
  'spent_usd',
  'estimated_request_cost_usd',
  'account_current_spend_usd',
  'account_estimated_total_usd',
  'account_limit_usd',
  'account_soft_limit_usd',
  'flow_current_spend_usd',
  'flow_estimated_total_usd',
  'flow_limit_usd',
  'flow_soft_limit_usd',
  'trial_hosted_model_limit_usd',
  'trial_hosted_model_current_spend_usd',
  'trial_hosted_model_estimated_total_usd',
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function meteredUsage(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(meteredUsage);
  return (
    isRecord(value) && Object.keys(value).some((key) => resultMetering.has(key))
  );
}

// Match the feedback controller's snapshot only at the result root.
function removeFeedbackCost(result: Record<string, unknown>): void {
  const { continuation } = result;
  if (
    isRecord(continuation) &&
    typeof continuation.estimated_cost === 'number' &&
    typeof continuation.thread_id === 'string' &&
    typeof continuation.state === 'string' &&
    'stop_reason' in continuation &&
    Number.isInteger(continuation.repair_turns) &&
    Number.isInteger(continuation.max_turns) &&
    Number.isInteger(continuation.pending_feedback) &&
    'head_sha' in continuation &&
    typeof continuation.expires_at === 'string'
  ) {
    const copy = { ...continuation };
    delete copy.estimated_cost;
    result.continuation = copy;
  }
}

function withoutResultCost(
  value: unknown,
  field?: string,
  deliveryReport = false
): unknown {
  // An array element can be a report, but only a root object can carry feedback.
  if (Array.isArray(value))
    return value.map((item) => withoutResultCost(item, field ?? ''));
  if (!isRecord(value)) return value;
  const result = { ...value };
  for (const [key, item] of Object.entries(value)) {
    if (
      !field &&
      key === 'cost' &&
      typeof item === 'string' &&
      Number.isNaN(Number(item))
    )
      continue;
    if (
      resultMetering.has(key) ||
      (limitFields.has(field ?? '') && budgetAmounts.has(key))
    ) {
      delete result[key];
    } else if (key === 'usage' && meteredUsage(item)) {
      delete result[key];
    } else if (envelopes.has(key) || key === 'budget') {
      result[key] = withoutResultCost(item, key);
    }
  }
  if (field === undefined) removeFeedbackCost(result);
  if (
    deliveryReport ||
    (!field &&
      result.schema === 'preloop.delivery_report/v1' &&
      isRecord(result.spend) &&
      result.spend.source === 'gateway')
  ) {
    removeReportCost(result);
  } else if (!field && result.schema === 'preloop.review.portfolio/v1') {
    removePortfolioCost(result);
  }
  return result;
}

/** A server grant can cover an unknown price. Only a measured value
 * disambiguates an older response without a permission marker. */
export function reportPriceReadable(
  row: Pick<DeliveryReportRow, 'cost_withheld' | 'cost_usd'>
): boolean {
  return (
    row.cost_withheld === false ||
    (row.cost_withheld === undefined && Number.isFinite(row.cost_usd))
  );
}

/** Dedicated report reads also cover documents without finalizer markers.
 * A legacy null is ambiguous, so never recover prices from nested fields. */
export function visibleDeliveryReport<
  T extends DeliveryReportRow & { report?: DeliveryReportDocument },
>(row: T, allowed: boolean): T {
  const withheld = row.cost_withheld || !allowed;
  if (allowed && reportPriceReadable(row)) return row;

  const copy = { ...row, cost_usd: null };
  delete copy.cost_per_pr;
  delete copy.cost;
  if (withheld) copy.cost_withheld = true;
  if (row.report) {
    copy.report = withoutResultCost(
      row.report,
      undefined,
      true
    ) as DeliveryReportDocument;
  }
  return copy;
}

const reportFields = [
  'spend_usd',
  'cost_per_pr',
  'per_run_usd',
  'monthly_usd',
  'spent_this_month_usd',
  'credit_available_usd',
  'price_usd',
  'priced_usd',
  'provider_reported_usd',
  'priced_requests',
  'executions_with_prices',
  'attributed_executions',
  'unattributed_executions',
  'unpriced',
  'runs',
  'reviewer_week',
  'pull_request_cost',
  'report_markdown',
];
const reportMetering = new Set([
  ...resultMetering,
  ...budgetAmounts,
  ...reportFields,
  'spend',
]);

function withoutReportUsage(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutReportUsage);
  if (!isRecord(value)) return value;
  const copy = { ...value };
  for (const [key, item] of Object.entries(value)) {
    if (
      key === 'cost' &&
      typeof item === 'string' &&
      Number.isNaN(Number(item))
    )
      continue;
    if (reportMetering.has(key) || (key === 'usage' && meteredUsage(item)))
      delete copy[key];
    else copy[key] = withoutReportUsage(item);
  }
  return copy;
}

function removeReportCost(result: Record<string, unknown>): void {
  for (const key of reportFields) delete result[key];
  for (const key of [
    'spend',
    'delta',
    'summary',
    'shipped',
    'closed_issues',
    'open_past_window',
    'open_questions',
    'follow_ups',
    'reopen_requests',
    'proposal_actions',
  ]) {
    if (key in result) result[key] = withoutReportUsage(result[key]);
  }
}

function removePortfolioCost(result: Record<string, unknown>): void {
  for (const [section, amounts] of [
    ['inputs_declared', ['max_cost_usd', 'max_cost_usd_per_child']],
    ['fan_out', ['max_cost_usd_per_child']],
    ['rollup', ['children_cost_usd']],
  ] as const) {
    const fields = result[section];
    if (!isRecord(fields)) continue;
    const copy = { ...fields };
    for (const key of amounts) delete copy[key];
    result[section] = copy;
  }

  if (!Array.isArray(result.projects)) return;
  result.projects = result.projects.map((project) => {
    if (!isRecord(project)) return project;
    const row = { ...project };
    delete row.cost_usd;
    if (Array.isArray(project.lenses)) {
      row.lenses = project.lenses.map((lens) => {
        if (!isRecord(lens) || !isRecord(lens.child)) return lens;
        const child = { ...lens.child };
        delete child.cost_usd;
        return { ...lens, child };
      });
    }
    return row;
  });
}

function withoutUsage(value: unknown, source?: 'status' | 'gateway'): unknown {
  if (Array.isArray(value))
    return value.map((item) => withoutUsage(item, source));
  if (!isRecord(value)) return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(
        ([key]) =>
          !usageKeys.has(key) &&
          !tokenFields.has(key) &&
          !key.endsWith('_usd') &&
          (key.startsWith('max_') || !/_tokens(_details|_reported)?$/.test(key))
      )
      .map(([key, item]) => [
        key,
        source === 'status' && key === 'result'
          ? withoutResultCost(item)
          : envelopes.has(key) || (source === 'gateway' && key === 'meta_data')
            ? withoutUsage(item, source === 'gateway' ? source : undefined)
            : item,
      ])
  );
}

/** A live event or older server can still carry spend in the expanded payload. */
export function visibleEvent<T extends { type: string; payload: unknown }>(
  event: T,
  allowed: boolean
): T {
  if (allowed) return event;
  const usageOnly = [
    'token_usage_update',
    'budget_update',
    'budget_health_updated',
  ].includes(event.type);
  if (
    !usageOnly &&
    ![
      'model_gateway_call',
      'model_gateway_request_started',
      'status_update',
      'milestone',
    ].includes(event.type)
  )
    return event;

  // Older frames can carry metering beside the payload as well as inside it.
  const gateway =
    event.type.startsWith('model_gateway_') ||
    event.type === 'budget_health_updated'
      ? 'gateway'
      : undefined;
  const projected = withoutUsage(event, gateway) as T;
  if (usageOnly) return { ...projected, payload: {} };
  const payload = event.payload as Record<string, unknown> | undefined;
  if (event.type === 'milestone' && payload?.milestone === 'tree_stopped') {
    const message = payload.message;
    return {
      ...projected,
      payload: withoutUsage({
        ...payload,
        message:
          typeof message === 'string'
            ? message.split('; tree cost ')[0]
            : message,
      }),
    };
  }
  return {
    ...projected,
    payload: withoutUsage(
      event.payload,
      event.type === 'status_update' ? 'status' : gateway
    ),
  };
}
