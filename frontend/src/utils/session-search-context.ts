import { consoleHref } from '../console-route-aliases';
import { randomUuid } from './random-uuid';

// The account explorer mounts after asynchronous routing. Only a short-lived
// opaque handle travels through the router. No query goes into web storage.
let pending: { key: string; query: string } | undefined;

export function sessionSearchPath(query: string): string {
  const key = randomUuid();
  pending = { key, query };
  window.setTimeout(() => {
    if (pending?.key === key) pending = undefined;
  }, 30000);
  return consoleHref('/console/runtime-sessions?searchRef=' + key);
}

export function takeSessionSearch(key: string | null): string | undefined {
  if (!pending || pending.key !== key) return;
  const { query } = pending;
  pending = undefined;
  return query;
}
