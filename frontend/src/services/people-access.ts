import { ApiError, fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import type { CursorSource } from '../console-paging';

export type Principal = 'users' | 'teams' | 'agents';

export interface Assignment {
  id: string;
  subject_id: string;
  name: string;
  kind: Principal;
  selection: string | null;
  source: string;
  enabled: boolean;
  changed: string;
  roles: string[];
  members: number;
  set_id: string | null;
}

export interface AccessPage<T> {
  items: T[];
  next_cursor: string | null;
  first?: T;
  can_manage?: boolean;
}

/** Keep drafts and confirmation revisions out of the list cache. */
export async function accessRead<T>(
  path: string,
  signal?: AbortSignal,
  method = 'GET',
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    passive: true,
    signal,
    method,
    ...(body === undefined
      ? {}
      : {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw new ApiError(
      typeof detail === 'string'
        ? detail
        : 'Could not check access. Try again.',
      response.status
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export function accessSource<T>(
  path: string,
  onPage?: (page: AccessPage<T>, cursor: string | null) => void
): CursorSource<T> {
  const url = path + (path.includes('?') ? '&' : '?');
  return {
    async page(cursor, limit, signal) {
      const page = await accessRead<AccessPage<T>>(
        url +
          'limit=' +
          limit +
          (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''),
        signal
      );
      if (!signal.aborted) onPage?.(page, cursor);
      return {
        items: page.items,
        nextCursor: page.next_cursor,
        first: page.first,
      };
    },
    count: (signal) => accessRead(url + 'count=true', signal),
  };
}

export function accessChanged(): void {
  const cache = currentConsoleSession()?.cache;
  cache?.invalidate(
    ...[
      'people',
      'team-directory',
      'access-directory',
      'person-access',
      'person-activity',
      'access-samples',
      'approval-case',
      'console.inbox',
      'home',
    ].flatMap((key) => [key, key + '.count'])
  );
  window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
}
