import { ApiError } from '../api';

/** What the sign-in and registration pages say until the API answers. */
export const STARTING_MESSAGE = 'Preloop is still starting, retrying';

/** Timing of the retries. An object, so tests can shorten it. */
export const startupRetry = { delayMs: 3000, limitMs: 10 * 60 * 1000 };

/**
 * True for a 502 or 503 that the web server sent because the API behind it is
 * not up yet. A 503 with Preloop's own explanation is an answer, not a wait.
 */
export function isStartingUp(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    !error.answered &&
    (error.status === 502 || error.status === 503)
  );
}

/**
 * Repeat a request until the API behind the web server answers it.
 *
 * @param request Sends the request.
 * @param onWaiting Called before each wait, to show the starting message.
 * @param active Returns false once the page is gone, which ends the retries.
 */
export async function untilStarted<T>(
  request: () => Promise<T>,
  onWaiting: () => void,
  active: () => boolean
): Promise<T> {
  const giveUpAt = Date.now() + startupRetry.limitMs;
  for (;;) {
    try {
      return await request();
    } catch (error) {
      if (!isStartingUp(error) || !active()) throw error;
      if (Date.now() >= giveUpAt) {
        throw new Error(
          'Preloop has not started. On the server, run "docker compose ps" and "docker compose logs api" to see why.'
        );
      }
      onWaiting();
      await new Promise((resolve) => setTimeout(resolve, startupRetry.delayMs));
      if (!active()) throw error;
    }
  }
}
