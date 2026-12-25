/** Authenticated console reads. An older server may lack either endpoint. */
import { ApiError, fetchWithAuth, fetchWithTimeout } from './api';
import { REST_API_PREFIX } from './api-path';
import type {
  ConsoleNavigation,
  ConsolePreferences,
  ConsolePreferenceUpdate,
} from './utils/console-preferences';

const base = REST_API_PREFIX + '/console';

/** The server answered, but not with a console preference. */
export class InvalidConsoleAnswer extends Error {}

async function request<T extends { scope: string }>(
  path: string,
  signal: AbortSignal,
  patch?: ConsolePreferenceUpdate & { revision: string }
): Promise<T | null> {
  const response = await fetchWithAuth(base + path, {
    signal,
    cache: 'no-store',
    passive: !patch,
    ...(patch && {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  });
  if (response.status === 404 || response.status === 405) return null;
  if (!response.ok)
    throw new ApiError('Console request failed.', response.status);
  const data = await response.json().catch((error: unknown) => {
    // A page instead of data. A dropped connection stays a network error.
    if (error instanceof SyntaxError)
      throw new InvalidConsoleAnswer('Invalid console response.');
    throw error;
  });
  if (!data?.scope) throw new InvalidConsoleAnswer('Invalid console response.');
  return data;
}

export function fetchConsolePreferences(
  signal: AbortSignal
): Promise<ConsolePreferences | null> {
  return request('/me', signal);
}

export function patchConsolePreferences(
  patch: ConsolePreferenceUpdate & { revision: string },
  signal: AbortSignal
): Promise<ConsolePreferences | null> {
  return request('/me', signal, patch);
}

/** The person's own built-in agent work that a switch to Classic ends. */
export interface ConsoleAgentWork {
  conversations: number;
  changes: number;
}

/** Null when the server cannot say, so the caller has to ask the person. */
export async function fetchConsoleAgentWork(): Promise<ConsoleAgentWork | null> {
  try {
    const response = await fetchWithTimeout(
      base + '/me/agent-work',
      { cache: 'no-store', passive: true } as RequestInit,
      // The person waits for this one. No answer in time asks, to be safe.
      2000
    );
    const data = response.ok ? await response.json() : null;
    return Number.isInteger(data?.conversations) &&
      Number.isInteger(data?.changes)
      ? data
      : null;
  } catch {
    return null;
  }
}

export function fetchConsoleNavigation(
  signal: AbortSignal
): Promise<ConsoleNavigation | null> {
  return request('/navigation', signal);
}
