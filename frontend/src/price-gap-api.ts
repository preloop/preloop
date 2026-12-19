import { extractErrorMessage, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';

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
  const cache = currentConsoleSession()?.cache;
  const url = `${BASE}/dismissals/${encodeURIComponent(id)}`;
  const response = await fetchWithAuth(url, {
    method: 'DELETE',
    // Never forward or replay a personal write after a redirect or sign-in.
    redirect: 'manual',
    isCurrent: () => !cache?.disposed,
    verifySession: async () => false,
  });
  const direct =
    !response.redirected &&
    (!response.url || response.url === new URL(url, location.href).href);
  if (direct && response.status === 204) return;
  // Only the dismissal handler's own 404 means it was already restored.
  // An older server may have no route at all.
  const type = response.headers.get('Content-Type')?.split(';')[0].trim();
  if (
    direct &&
    response.status === 404 &&
    type?.toLowerCase() === 'application/json'
  ) {
    const body = await response.json().catch(() => null);
    if (body?.detail === 'Dismissal not found') return;
  }
  throw new PriceGapError('Could not restore this notice.', response.status);
}

/** At most this many aliases per targeted read, and rows per personal page. */
export const PRICE_GAP_PAGE = 50;

/** One reply of a targeted or paged read. */
export interface PriceGapPage {
  items: PriceGap[];
  /** Rows matching the read; for `dismissedOnly` the person's whole total. */
  total: number;
  /**
   * The reply answers for everything asked: an alias absent from it has no
   * open gap. False only for the bounded top page of a large account; an
   * older server that does not say is treated as not complete.
   */
  complete: boolean;
}

/**
 * Read exact aliases (up to {@link PRICE_GAP_PAGE}) wherever they rank, or one
 * page of this person's own dismissed gaps with its total. Never the whole
 * account: large accounts have more gaps than one reply holds.
 */
export async function readPriceGaps(
  options: {
    aliases?: string[];
    dismissedOnly?: boolean;
    includeDismissed?: boolean;
    offset?: number;
    limit?: number;
    signal?: AbortSignal;
  } = {}
): Promise<PriceGapPage> {
  const params = new URLSearchParams();
  for (const alias of options.aliases ?? []) params.append('alias', alias);
  if (options.dismissedOnly) params.set('dismissed', 'only');
  if (options.includeDismissed) params.set('include_dismissed', 'true');
  if (options.offset) params.set('offset', String(options.offset));
  if (options.limit !== undefined) params.set('limit', String(options.limit));
  const query = params.toString();
  const response = await fetchWithAuth(BASE + (query ? `?${query}` : ''), {
    signal: options.signal,
  });
  if (!response.ok) await failure(response, 'Could not load price gaps.');
  const body = (await response.json().catch(() => null)) as {
    items?: unknown;
    total?: unknown;
    complete?: unknown;
  } | null;
  if (!Array.isArray(body?.items))
    throw new PriceGapError('Could not read price gaps.', 0);
  return {
    items: body.items as PriceGap[],
    total: typeof body.total === 'number' ? body.total : body.items.length,
    complete: body.complete === true,
  };
}
