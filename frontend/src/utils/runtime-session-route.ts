import { isNewConsole } from './console-preferences';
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
  const params = new URLSearchParams(search);
  params.set('sessionId', sessionId);
  return `/console/${isNewConsole() ? 'sessions' : 'runtime-sessions'}?${params.toString()}${hash}`;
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
