import { readStatus } from '../console-read-cache';

/**
 * Keep actionable validation messages, but never expose refusal or server
 * error details. An HTTP reply can also say "Failed to fetch flow", so only
 * suggest a connection failure when there was no HTTP status.
 */
export function readableError(error: unknown, fallback: string): string {
  const status = readStatus(error) ?? 0;
  if ([401, 403, 404].includes(status) || status >= 500) return fallback;

  const message = error instanceof Error ? error.message.trim() : '';
  if (!message) return fallback;
  if (
    /^(failed to fetch|load failed|networkerror\b|network request failed)/i.test(
      message
    )
  )
    return status ? fallback : `${fallback} The server could not be reached.`;
  return message;
}
