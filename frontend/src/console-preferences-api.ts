/** Authenticated console reads. An older server may lack either endpoint. */
import { ApiError, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type {
  ConsoleNavigation,
  ConsolePreferences,
  ConsolePreferenceUpdate,
} from './utils/console-preferences';

const base = REST_API_PREFIX + '/console';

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
  const data = await response.json();
  if (!data?.scope) throw new Error('Invalid console response.');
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

export function fetchConsoleNavigation(
  signal: AbortSignal
): Promise<ConsoleNavigation | null> {
  return request('/navigation', signal);
}

/** The effective member's waiting decisions, independent of preview size. */
export function fetchInboxCount(signal: AbortSignal): Promise<{
  scope: string;
  count: number;
  next_expiry: string | null;
} | null> {
  return request('/inbox/count', signal);
}
