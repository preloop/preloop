import { getUserProfile } from '../../api';
import { currentConsoleSession } from '../../console-session';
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
    ...(row.result != null && { result: withoutCharges(row.result, 'result') }),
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
const envelopes = new Set([
  'stream_events',
  'response',
  'choices',
  'result',
  'message',
  'delta',
  'data',
  'usage',
  'token_usage',
  'usage_metadata',
  'usage_details',
  'usageMetadata',
  'resume_totals',
  'execution_limits',
  'children',
  '_stop_coverage',
]);

function withoutCharges(
  value: unknown,
  context?: 'status' | 'result'
): unknown {
  if (Array.isArray(value)) return value.map((item) => withoutCharges(item));
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(
        ([key, item]) =>
          (context === 'result' &&
            key === 'cost' &&
            typeof item === 'string') ||
          (!chargeKeys.has(key) && !key.endsWith('_usd'))
      )
      .map(([key, item]) => [
        key,
        envelopes.has(key)
          ? withoutCharges(
              item,
              context === 'status' && key === 'result' ? 'result' : undefined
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
  const payload = event.payload as Record<string, unknown> | undefined;
  if (event.type === 'status_update') {
    return { ...event, payload: withoutCharges(payload, 'status') };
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
  return { ...event, payload: withoutCharges(event.payload) };
}
