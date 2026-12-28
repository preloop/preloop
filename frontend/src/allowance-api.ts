/**
 * The allowance for built-in models, from the billing extension.
 *
 * A server without the extension has no such address and answers 404. That
 * reads as "nothing to show", like a plan without a limit does.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

const URL = `${REST_API_PREFIX}/billing/allowance`;

export interface AllowanceWay {
  kind: 'credit' | 'plan' | 'own_model';
  label: string;
  /** Null when the reader may not do it; the detail says whom to ask. */
  path: string | null;
  detail: string;
}

export interface AllowanceStatus {
  available: true;
  allowance: {
    basis: 'monthly' | 'one_time';
    limit_usd: string;
    spent_usd: string;
    left_usd: string;
    period_start: string;
    renews_on: string | null;
  };
  enforcement: { metered: boolean; active: boolean; starts_on: string | null };
  credit_usd: string;
  /** What happens at 100 percent, on this server at this time. */
  at_limit: string[];
  renewal: string;
  ways: AllowanceWay[];
  /** The last line that was announced; null before the first. */
  notice: { key: string; line: number; title: string; text: string } | null;
  own_model: {
    default_model: string | null;
    default_is_built_in: boolean;
    flows: { id: string; name: string }[];
    can_edit_models: boolean;
  };
}

export interface AllowanceLine {
  key: string;
  name: string;
  cost_usd: string;
  /** Null for the part that no usage record explains. */
  calls: number | null;
}

export const ALLOWANCE_DIMENSIONS = {
  sources: 'Source',
  kinds: 'Kind',
  flows: 'Flow',
  people: 'Person',
  models: 'Model',
  days: 'Day',
} as const;

export type AllowanceDimension = keyof typeof ALLOWANCE_DIMENSIONS;

export type AllowanceBreakdown = {
  period_start: string;
  period_end: string;
  total_usd: string;
  from_allowance_usd: string;
  from_credit_usd: string;
  metered_since: string | null;
  not_metered_usd: string;
  account_wide: boolean;
} & Record<AllowanceDimension, AllowanceLine[]>;

export type AllowancePeriod = 'current' | 'previous';

async function read<T>(url: string, signal?: AbortSignal): Promise<T | null> {
  const response = await fetchWithAuth(url, { signal });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Allowance: HTTP ${response.status}`);
  return (await response.json()) as T;
}

/** Where the account stands, or null when there is no allowance to show. */
export async function getAllowance(
  signal?: AbortSignal
): Promise<AllowanceStatus | null> {
  const found = await read<AllowanceStatus | { available: false }>(URL, signal);
  return found?.available ? found : null;
}

/** Where one month of built-in model spend went. */
export function getAllowanceBreakdown(
  period: AllowancePeriod,
  signal?: AbortSignal
): Promise<AllowanceBreakdown | null> {
  return read(`${URL}/breakdown?period=${period}`, signal);
}
