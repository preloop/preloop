/**
 * The message to show for a failed request. The browser's own wording for a
 * lost connection ("Failed to fetch", "Load failed", "NetworkError ...") says
 * nothing about what could not be read, so it becomes `fallback` plus a
 * sentence about the connection. Server messages pass through.
 */
export function readableError(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message.trim() : '';
  if (!message) return fallback;
  if (
    /^(failed to fetch|load failed|networkerror\b|network request failed)/i.test(
      message
    )
  )
    return `${fallback} The server could not be reached.`;
  return message;
}
