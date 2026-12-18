import { getUserProfile } from '../../api';
import { currentConsoleSession } from '../../console-session';
import type {
  DeliveryReportDocument,
  DeliveryReportRow,
} from '../../delivery-reports-api';
import { hasPermission, type UserPermissions } from '../../permissions';

/** Classic can also mount without a preference cache. Only a resolved
 * membership can establish that RBAC is off. */
export async function executionPermissions(): Promise<UserPermissions> {
  const session = currentConsoleSession();
  if (session) return session.permissions;
  const profile = await getUserProfile().catch(() => null);
  if (!profile || profile.enroll_only) return undefined;
  // Older OSS profiles omitted the allow-list entirely.
  if (profile.permissions === undefined && profile.id && profile.account_id)
    return null;
  return profile.permissions === null || Array.isArray(profile.permissions)
    ? profile.permissions
    : undefined;
}

export function canReadCost(permissions: UserPermissions): boolean {
  return permissions !== undefined && hasPermission(permissions, 'view_cost');
}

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
    ...(row.result != null && { result: withoutResultCost(row.result) }),
    cost_withheld: true,
    estimated_cost: null,
    cost_priced_at: null,
    resume_totals: row.resume_totals && {
      ...row.resume_totals,
      estimated_cost: null,
    },
  };
  if (details && (details._stop_coverage || details._children)) {
    const clean = { ...details };
    if (details._stop_coverage)
      clean._stop_coverage = withoutCharges(details._stop_coverage);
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
                ? { ...child, metadata: withoutCharges(child.metadata) }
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

const chargeKeys = new Set([
  'estimated_cost',
  'total_estimated_cost',
  'estimated_cost_usd',
  'total_estimated_cost_usd',
  'total_cost_usd',
  'cost',
  'cost_usd',
  'cost_details',
  'api_equivalent_cost',
  'api_equivalent_cost_usd',
  'budget',
  'budget_used',
  'budget_limit',
  'budget_remaining',
  'unpriced_requests',
  'unpriced_tokens',
  'cost_priced_at',
  'cost_is_partial',
  'pricing_available',
  'has_pricing',
  'preloop.ai/cost',
  'tree_cost_usd',
  'own_cost_usd',
]);
const usageFields = new Set([
  'usage',
  'token_usage',
  'usage_metadata',
  'usage_details',
  'usageMetadata',
  'resume_totals',
  'execution_limits',
]);
const envelopes = new Set([
  ...usageFields,
  'stream_events',
  'response',
  'choices',
  'result',
  'message',
  'delta',
  'data',
  'children',
  '_stop_coverage',
]);
const tokenDetails = new Set([
  'prompt_tokens_details',
  'completion_tokens_details',
  'input_tokens_details',
  'output_tokens_details',
]);
const tokenFields = new Set([
  ...tokenDetails,
  'input_tokens',
  'output_tokens',
  'prompt_tokens',
  'completion_tokens',
  'total_tokens',
  'promptTokenCount',
  'candidatesTokenCount',
  'totalTokenCount',
]);

// Match the server's artifact projection on older detail and status responses.
// A budget can also be part of the application document.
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

function withoutResultCost(value: unknown, field = ''): unknown {
  if (Array.isArray(value))
    return value.map((item) => withoutResultCost(item, field));
  if (!isRecord(value)) return value;
  const metered =
    usageFields.has(field) &&
    Object.keys(value).some((key) => tokenFields.has(key));
  const result = { ...value };
  for (const [key, item] of Object.entries(value)) {
    if (!field && key === 'cost' && typeof item === 'string') continue;
    if (key === 'budget' && !metered) {
      result[key] = withoutResultCost(item, key);
    } else if (
      chargeKeys.has(key) ||
      (metered && key.endsWith('_usd')) ||
      ((field === 'budget' || field === 'execution_limits') &&
        budgetAmounts.has(key))
    ) {
      delete result[key];
    } else if (metered && tokenDetails.has(key)) {
      result[key] = withoutCharges(item);
    } else if (envelopes.has(key)) {
      result[key] = withoutResultCost(item, key);
    }
  }
  if (!field) removeFeedbackCost(result);
  if (
    !field &&
    result.schema === 'preloop.delivery_report/v1' &&
    isRecord(result.spend) &&
    result.spend.source === 'gateway'
  ) {
    removeReportCost(result);
  } else if (!field && result.schema === 'preloop.review.portfolio/v1') {
    removePortfolioCost(result);
  }
  return result;
}

/** Dedicated report reads also cover documents without finalizer markers.
 * A legacy null is ambiguous, so never recover prices from nested fields. */
export function visibleDeliveryReport<
  T extends DeliveryReportRow & { report?: DeliveryReportDocument },
>(row: T): T {
  const withheld =
    row.cost_withheld ||
    !hasPermission(currentConsoleSession()?.permissions, 'view_cost');
  if (
    !withheld &&
    (row.cost_withheld === false || Number.isFinite(row.cost_usd))
  )
    return row;

  const copy = { ...row, cost_usd: null };
  if (withheld) copy.cost_withheld = true;
  if (row.report) {
    const report = { ...row.report };
    removeFeedbackCost(report);
    removeReportCost(report);
    copy.report = report;
  }
  return copy;
}

function removeReportCost(result: Record<string, unknown>): void {
  const { spend, delta, shipped } = result;
  if (isRecord(spend)) {
    const counters = { ...spend };
    delete counters.cost_usd;
    delete counters.limit_usd;
    result.spend = counters;
  }
  delete result.report_markdown;
  if (isRecord(delta) && isRecord(delta.previous_report)) {
    const previous = { ...delta.previous_report };
    delete previous.spend_usd;
    result.delta = { ...delta, previous_report: previous };
  }
  if (Array.isArray(shipped)) {
    result.shipped = shipped.map((change) => {
      if (!isRecord(change)) return change;
      const copy = { ...change };
      delete copy.cost_usd;
      return copy;
    });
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

function withoutCharges(
  value: unknown,
  context?: 'status',
  hideTokens = false
): unknown {
  if (Array.isArray(value))
    return value.map((item) => withoutCharges(item, undefined, hideTokens));
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(
        ([key]) =>
          !chargeKeys.has(key) &&
          !key.endsWith('_usd') &&
          !(hideTokens && tokenFields.has(key))
      )
      .map(([key, item]) => [
        key,
        context === 'status' && key === 'result'
          ? withoutResultCost(item)
          : envelopes.has(key)
            ? withoutCharges(item, undefined, hideTokens)
            : item,
      ])
  );
}

/** A live event or older server can still carry spend in the expanded payload. */
export function visibleEvent<T extends { type: string; payload: unknown }>(
  event: T,
  allowed: boolean,
  hideTokens = false
): T {
  if (allowed) return event;
  const payload = event.payload as Record<string, unknown> | undefined;
  if (event.type === 'status_update') {
    return { ...event, payload: withoutCharges(payload, 'status', hideTokens) };
  }
  if (event.type === 'milestone' && payload?.milestone === 'tree_stopped') {
    const message = payload.message;
    return {
      ...event,
      payload: withoutCharges({
        ...payload,
        message:
          typeof message === 'string'
            ? message.split('; tree cost ')[0]
            : message,
      }),
    };
  }
  if (
    ![
      'model_gateway_call',
      'token_usage_update',
      'budget_update',
      'budget_health_updated',
    ].includes(event.type)
  )
    return event;
  return {
    ...event,
    payload: withoutCharges(event.payload, undefined, hideTokens),
  };
}
