import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type { AccessSample } from './components/what-this-allows';

export interface CreationPlan {
  plan_digest: string;
  trigger: string;
  runner: string;
  repositories: string[];
  tools: string[];
  model: string | null;
  requirements: string[];
  blockers: string[];
  /** Nobody has said yet how the repository's code is checked. */
  checks_required?: boolean;
  samples: AccessSample[];
  unknowns: string[];
  price: {
    currency: string;
    input_per_1m?: number;
    output_per_1m?: number;
    blended_per_1m?: number;
    request_price?: number;
    cached_input_per_1m?: number;
  } | null;
}
export interface CreationReceipt {
  saved: true;
  flow_id?: string;
  enabled?: boolean;
  source?: string;
  name?: string;
  can_view_runs?: boolean;
  first_execution_id?: string | null;
}
export interface FlowChoice {
  id: string;
  name: string;
  slug?: string;
  account_id?: string;
  description?: string;
  trigger_event_source?: string;
  trigger_event_types?: string[];
  agent_type?: string;
  supports_persistent?: boolean;
  provider_name?: string;
  is_default?: boolean;
  tool_count?: number;
  reads_artifacts?: boolean;
  origin?: string;
  prerequisite?: string;
  clones?: boolean;
  publishes?: boolean;
}
export class CreationError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

async function request<T>(
  path: string,
  signal: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/flows/${path}`, {
    signal,
    ...(body
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail
              .map((d) =>
                d.loc?.includes('schedule_config')
                  ? 'Enter a valid schedule and time zone.'
                  : d.msg
              )
              .filter(Boolean)[0]
          : null;
    throw new CreationError(
      message || 'Could not check the flow. Try again.',
      response.status
    );
  }
  return response.json();
}

export const previewCreation = (
  flow: object,
  signal: AbortSignal
): Promise<CreationPlan> => request('creation/preview', signal, flow);
export interface CheckSuggestion {
  repository: string | null;
  command: string | null;
  detected_from: string | null;
}
export const suggestCheck = (
  flow: object,
  signal: AbortSignal
): Promise<CheckSuggestion> =>
  request('creation/check-suggestion', signal, flow);
export const createReviewedFlow = (
  flow: object,
  plan_digest: string,
  request_id: string,
  signal: AbortSignal
): Promise<CreationReceipt> =>
  request('creation', signal, { flow, plan_digest, request_id });
export const creationReceipt = (
  id: string,
  signal: AbortSignal
): Promise<CreationReceipt> =>
  request('creation/' + encodeURIComponent(id), signal);

export async function creationChoices(
  filters: Record<string, string>,
  signal: AbortSignal
): Promise<{ items: FlowChoice[]; matched: number }> {
  if (filters.kind === 'flow') {
    const path =
      'summary?' +
      new URLSearchParams({ q: filters.search, skip: filters.offset });
    const [items, count] = await Promise.all([
      request<FlowChoice[]>(path + '&limit=50', signal),
      fetchWithAuth(`${REST_API_PREFIX}/flows/${path}&limit=0`, {
        signal,
        passive: true,
      }),
    ]);
    if (!count.ok)
      throw new CreationError('Could not load choices.', count.status);
    const total = count.headers.get('X-Total-Count');
    const matched = Number(total);
    if (
      !Array.isArray(items) ||
      items.length > 50 ||
      total == null ||
      !Number.isSafeInteger(matched) ||
      matched < 0
    )
      throw new Error('Invalid choices');
    return { items, matched };
  }
  const path = 'new/choices?' + new URLSearchParams(filters);
  const [page, count] = await Promise.all([
    request<{ items: FlowChoice[] }>(path, signal),
    request<{ matched: number }>(path + '&count_only=true', signal),
  ]);
  if (
    !Array.isArray(page.items) ||
    page.items.length > 50 ||
    !Number.isSafeInteger(count.matched) ||
    count.matched < 0 ||
    (!page.items.length && Number(filters.offset) < count.matched)
  )
    throw new Error('Invalid choices');
  return { items: page.items, matched: count.matched };
}
