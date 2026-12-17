import { extractErrorMessage, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

/** Why a model has unpriced past requests, as the server traced it. */
export type PriceGapCause =
  | 'ambiguous'
  | 'id_absent'
  | 'unavailable'
  | 'retired'
  | 'disabled'
  | 'renamed'
  | 'built_in'
  | 'priced_since'
  | 'unknown_price';

/** Whether the exact past period of a gap can be priced here, and if not why. */
export interface PriceGapHistorical {
  available: boolean;
  reason:
    | null
    | 'no_model_record'
    | 'shared_model'
    | 'attribution_uncertain'
    | 'ambiguous'
    | 'use_editor'
    | 'provider_unknown'
    | 'overrides_unavailable'
    | 'no_access'
    | 'window_too_long';
  provider: string | null;
  model_alias: string;
  ai_model_id: string | null;
  /** UTC, inclusive. */
  start: string;
  /** UTC, exclusive. */
  end: string;
}

export interface PriceGap {
  id: string;
  model_alias: string;
  requests: number;
  first_at: string;
  last_at: string;
  providers: string[];
  cause: PriceGapCause;
  ai_model_id: string | null;
  model_name: string | null;
  current_alias: string | null;
  fingerprint: string;
  editor: { available: boolean; ai_model_id: string | null };
  historical: PriceGapHistorical;
  dismissed: boolean;
}

/** A refused write that keeps its status: 409 means the gap changed. */
export class PriceGapError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

const BASE = `${REST_API_PREFIX}/console/price-gaps`;

async function failure(response: Response, fallback: string): Promise<never> {
  const data = await response.json().catch(() => ({}));
  throw new PriceGapError(extractErrorMessage(data, fallback), response.status);
}

/** Every open gap, with this person's dismissed ones marked when asked. */
export async function listPriceGaps(
  options: { includeDismissed?: boolean; signal?: AbortSignal } = {}
): Promise<PriceGap[]> {
  const query = options.includeDismissed ? '?include_dismissed=true' : '';
  const response = await fetchWithAuth(BASE + query, {
    signal: options.signal,
  });
  if (!response.ok) await failure(response, 'Could not load price gaps.');
  const body = (await response.json().catch(() => null)) as {
    items?: unknown;
  } | null;
  // An unexpected reply is not an empty list: the caller reports it unknown.
  if (!Array.isArray(body?.items))
    throw new PriceGapError('Could not read price gaps.', 0);
  return body.items as PriceGap[];
}

/**
 * Hide one gap from the signed-in person until a newer unpriced request
 * arrives or its cause changes. Never hides it from anyone else.
 */
export async function dismissPriceGap(gap: {
  id: string;
  fingerprint: string;
  last_at: string;
}): Promise<void> {
  const response = await fetchWithAuth(
    `${BASE}/dismissals/${encodeURIComponent(gap.id)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        fingerprint: gap.fingerprint,
        last_at: gap.last_at,
      }),
    }
  );
  if (!response.ok) await failure(response, 'Could not dismiss this notice.');
}

/** Show a gap this person dismissed again. */
export async function restorePriceGap(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${BASE}/dismissals/${encodeURIComponent(id)}`,
    { method: 'DELETE' }
  );
  if (!response.ok && response.status !== 404)
    await failure(response, 'Could not restore this notice.');
}
