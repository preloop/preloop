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
  if (row.result != null) projected.result = withoutUsage(row.result, 'result');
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

function withoutUsage(value: unknown, source?: 'status' | 'result'): unknown {
  if (Array.isArray(value)) return value.map((item) => withoutUsage(item));
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(
        ([key, item]) =>
          (source === 'result' &&
            key === 'cost' &&
            typeof item === 'string' &&
            Number.isNaN(Number(item))) ||
          (!usageKeys.has(key) &&
            !key.endsWith('_usd') &&
            (key.startsWith('max_') ||
              !/_tokens(_details|_reported)?$/.test(key)))
      )
      .map(([key, item]) => [
        key,
        envelopes.has(key)
          ? withoutUsage(
              item,
              source === 'status' && key === 'result' ? 'result' : undefined
            )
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
  const projected = withoutUsage(event) as T;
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
      event.type === 'status_update' ? 'status' : undefined
    ),
  };
}
