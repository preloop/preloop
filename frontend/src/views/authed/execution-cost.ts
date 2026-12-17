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
  if (row.result != null) projected.result = withoutUsage(row.result);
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
  'estimated_cost_usd',
  'cost',
  'cost_usd',
  'cost_details',
  'api_equivalent_cost',
  'api_equivalent_cost_usd',
  'budget',
  'budget_used',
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
  'tree_cost_usd',
  'own_cost_usd',
]);
const envelopes = new Set([
  'stream_events',
  'response',
  'result',
  'message',
  'delta',
  'data',
  'children',
  '_stop_coverage',
]);

function withoutUsage(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutUsage);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(
        ([key]) =>
          !usageKeys.has(key) &&
          (key.startsWith('max_') || !/_tokens(_details|_reported)?$/.test(key))
      )
      .map(([key, item]) => [
        key,
        envelopes.has(key) ? withoutUsage(item) : item,
      ])
  );
}

/** A live event or older server can still carry spend in the expanded payload. */
export function visibleEvent<T extends { type: string; payload: unknown }>(
  event: T,
  allowed: boolean
): T {
  if (allowed) return event;
  const payload = event.payload as Record<string, unknown> | undefined;
  if (event.type === 'milestone' && payload?.milestone === 'tree_stopped') {
    const message = payload.message;
    return {
      ...event,
      payload: withoutUsage({
        ...payload,
        message:
          typeof message === 'string'
            ? message.split('; tree cost ')[0]
            : message,
      }),
    };
  }
  if (
    ['token_usage_update', 'budget_update', 'budget_health_updated'].includes(
      event.type
    )
  )
    return { ...event, payload: {} };
  if (event.type !== 'model_gateway_call' && event.type !== 'status_update')
    return event;
  return { ...event, payload: withoutUsage(event.payload) };
}
