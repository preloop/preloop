import { isNewConsole } from './console-preferences';
import { router } from '../router';

/**
 * Hand this history entry to another address and render it. `router.render`
 * with `history: 'replace'` writes only when a route redirects, so a view
 * that forwards to a different path replaces the entry itself first.
 */
export async function replaceRoute(path: string): Promise<void> {
  const url = new URL(path, location.origin);
  history.replaceState(history.state, '', url.pathname + url.search + url.hash);
  await router.render(url.pathname + url.search + url.hash);
}
/**
 * `/console/runtime-sessions/<id>` is the URL people guess and paste. The
 * sessions page reads the selection from `?sessionId=`, so the path form
 * redirects there and keeps any other query parameters and the hash.
 */
export function runtimeSessionPathRedirect(
  sessionId: string,
  search = '',
  hash = ''
): string {
  if (isNewConsole()) return sessionCasePath(sessionId, search, hash);
  return legacySessionReader(sessionId, search, hash);
}

/** Today's reader selects a session from the list page's query. */
export function legacySessionReader(
  sessionId: string,
  search = '',
  hash = ''
): string {
  const params = new URLSearchParams(search);
  params.set('sessionId', sessionId);
  return `/console/runtime-sessions?${params.toString()}${hash}`;
}

/**
 * The new console's case for a session named by an old address. The path
 * wins over `?sessionId=`; positions and the fragment are kept, search text
 * is not (it stays in Back history only).
 */
export function sessionCasePath(
  sessionId: string,
  search = '',
  hash = ''
): string {
  const params = new URLSearchParams(search);
  params.delete('sessionId');
  params.delete('q');
  params.delete('searchRef');
  if (!params.has('mode') && params.has('replay')) {
    const replay = params.get('replay');
    params.set(
      'mode',
      replay === 'replay' || replay === 'optimize' ? replay : 'live'
    );
  }
  return (
    '/console/sessions/' +
    encodeURIComponent(sessionId) +
    (params.size ? '?' + params : '') +
    hash
  );
}

/** Only portable filters and positions travel with a session. Never copy search text. */
export function sessionPosition(id: string, search: string): string {
  const source = new URLSearchParams(search);
  if (source.get('sessionId') !== id) return '';
  const position = new URLSearchParams();
  for (const key of [
    'runId',
    'turn',
    'artifact',
    'spawn_id',
    'replay',
    'mode',
    'window',
    'compose',
    'range',
    'from',
    'to',
    'source_type',
    'status',
    'sort',
    'workspace_id',
    'has_artifacts',
  ]) {
    const value = source.get(key);
    if (value) position.set(key, value);
  }
  if (!position.toString()) return '';
  position.set('sessionId', id);
  return position.toString();
}
