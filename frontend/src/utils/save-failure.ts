/** Whether a request ended without an answer from the server. */
export function gotNoAnswer(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  return (
    error.name === 'TimeoutError' ||
    (error instanceof TypeError &&
      /failed to fetch|load failed|network|fetch failed/i.test(error.message))
  );
}

export const NOT_REACHED =
  'Could not reach Preloop. Nothing was saved. Try again.';
export const NOT_CERTAIN =
  'Preloop did not answer, so it may or may not be saved. Your entries are still here. Check your connection and try again.';

/**
 * A plain sentence for a failed request.
 *
 * A lost answer to a write that was sent is not proof that nothing was saved,
 * so only a check, or a browser that is offline, may say so.
 *
 * @param error What the request threw.
 * @param sent Whether the request could change something.
 * @param fallback Used when the error has no words of its own.
 */
export function failureText(
  error: unknown,
  sent = true,
  fallback = 'Could not save. Try again.'
): string {
  if (gotNoAnswer(error))
    return sent && navigator.onLine ? NOT_CERTAIN : NOT_REACHED;
  return (error instanceof Error && error.message) || fallback;
}
