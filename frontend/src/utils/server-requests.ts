import { fetchWithAuth, type AuthFetchOptions } from '../api';
import { REST_API_PREFIX } from '../api-path';

/** What a member asked for and what became of it. */
export interface ServerRequest {
  id: string;
  catalog_id: string | null;
  name: string;
  url: string | null;
  reason: string;
  state: 'pending' | 'connected' | 'declined' | 'withdrawn';
  decision_reason: string | null;
  server_id: string | null;
  created_at: string;
  updated_at: string;
}

const path = '/server-requests';
const KEPT = 'preloop.console.serverRequest';
/** Raised when the person's own requests changed. */
export const SERVER_REQUESTS_CHANGED = 'preloop:server-requests-changed';

async function request<T>(
  address: string,
  options: AuthFetchOptions = {}
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + address, {
    passive: !options.method,
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (response.ok) return (await response.json()) as T;
  const { detail } = await response.json().catch(() => ({ detail: '' }));
  if (typeof detail === 'string' && detail && response.status < 500)
    throw new Error(detail);
  // A refused field arrives as a list: say the first reason in plain words.
  const first: unknown = Array.isArray(detail) && detail[0]?.msg;
  throw new Error(
    typeof first === 'string'
      ? first.replace(/^Value error, /, '')
      : 'Could not complete the request. Try again.'
  );
}

export async function ownServerRequests(
  signal?: AbortSignal
): Promise<ServerRequest[]> {
  const page = await request<{ items: ServerRequest[] }>(path, {
    signal,
    cache: 'no-store',
  });
  return Array.isArray(page?.items) ? page.items : [];
}

export async function askForServer(
  body: { reason: string } & (
    { catalog_id: string } | { name: string; url?: string }
  ),
  signal?: AbortSignal
): Promise<ServerRequest> {
  return await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  });
}

export async function withdrawServerRequest(
  id: string
): Promise<ServerRequest> {
  return await request(`${path}/${encodeURIComponent(id)}/withdraw`, {
    method: 'POST',
  });
}

export async function readServerRequest(
  id: string,
  signal?: AbortSignal
): Promise<ServerRequest> {
  return await request(`${path}/${encodeURIComponent(id)}`, {
    signal,
    cache: 'no-store',
  });
}

export async function answerServerRequest(
  id: string,
  body: { server_id: string } | { reason: string },
  signal?: AbortSignal
): Promise<ServerRequest & { people: number }> {
  return await request(`${path}/${encodeURIComponent(id)}/answer`, {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  });
}

/** Provider sign-in leaves the page, so the request waits with its server. */
export function keepServerRequest(id: string, server: string): void {
  try {
    sessionStorage.setItem(KEPT, JSON.stringify([id, server]));
  } catch {
    // Without storage the request stays in the Inbox for an answer there.
  }
}

export function keptServerRequest(server: string): string {
  try {
    const kept: unknown = JSON.parse(sessionStorage.getItem(KEPT) || '[]');
    return Array.isArray(kept) && kept[1] === server ? String(kept[0]) : '';
  } catch {
    return '';
  }
}

export function forgetServerRequest(): void {
  try {
    sessionStorage.removeItem(KEPT);
  } catch {
    // Nothing was kept.
  }
}
