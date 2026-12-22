import { LOCATION_CHANGED } from '../router';

/**
 * The header on a dashboard read the server turned away before running it.
 * Every other 503 lacks it, and is left to the caller.
 */
export const REFUSAL_HEADER = 'Preloop-Refusal';
export const DASHBOARD_READ_REFUSED = 'dashboard-read';
/** How often one read is asked again before its refusal is shown. */
export const MAX_READ_RETRIES = 4;
/** A server that asks for longer than this gets no retry. */
const MAX_RETRY_AFTER_SECONDS = 15;

export interface ReadRetry {
  /** Reads that ask the same question. */
  key: string;
  /** Nobody asked for this read, so it gives way to one already waiting. */
  passive?: boolean;
  signal?: AbortSignal | null;
  /** Whether somebody still wants the answer. */
  wanted: () => boolean;
}

/** How many reads of each URL are waiting to ask again. */
const waiting = new Map<string, number>();

export function isRefusedRead(response: Response): boolean {
  return (
    response.status === 503 &&
    response.headers.get(REFUSAL_HEADER) === DASHBOARD_READ_REFUSED
  );
}

/**
 * Never sooner than the server asked. The spread doubles each time, so tabs
 * that were refused together do not come back together.
 */
export function readRetryDelay(
  retryAfter: string | null,
  attempt: number,
  random = Math.random
): number | null {
  const seconds = Number(retryAfter?.trim() || NaN);
  if (!(seconds >= 0 && seconds <= MAX_RETRY_AFTER_SECONDS)) return null;
  return seconds * 1000 + random() * 1000 * 2 ** attempt;
}

/** Wait, but end at once when the answer is no longer wanted. */
function pause(ms: number, { signal, wanted }: ReadRetry): Promise<void> {
  return new Promise((resolve) => {
    const done = (): void => {
      window.clearTimeout(timer);
      signal?.removeEventListener('abort', done);
      window.removeEventListener(LOCATION_CHANGED, check);
      window.removeEventListener('auth-change', check);
      resolve();
    };
    const check = (): void => {
      if (!wanted()) done();
    };
    const timer = window.setTimeout(done, ms);
    signal?.addEventListener('abort', done);
    window.addEventListener(LOCATION_CHANGED, check);
    window.addEventListener('auth-change', check);
  });
}

/**
 * Ask again, a few times, for a read the server was too busy to start.
 *
 * The caller keeps waiting meanwhile, so a page stays in its loading state and
 * whatever holds refreshes back until a read settles still does. Any other
 * answer, and the last refusal, goes to the caller unchanged.
 */
export async function retryRefusedRead(
  response: Response,
  read: () => Promise<Response>,
  retry: ReadRetry
): Promise<Response> {
  const { key, passive, signal, wanted } = retry;
  const others = waiting.get(key) ?? 0;
  // The next tick of a poll asks again anyway.
  if (passive && others) return response;
  waiting.set(key, others + 1);
  try {
    for (
      let attempt = 0;
      attempt < MAX_READ_RETRIES && isRefusedRead(response) && wanted();
      attempt++
    ) {
      const delay = readRetryDelay(
        response.headers.get('Retry-After'),
        attempt
      );
      if (delay === null) break;
      await pause(delay, retry);
      // What fetch itself does when its caller has gone.
      signal?.throwIfAborted();
      if (!wanted()) break;
      response = await read();
    }
    return response;
  } finally {
    const left = (waiting.get(key) ?? 1) - 1;
    if (left) waiting.set(key, left);
    else waiting.delete(key);
  }
}
