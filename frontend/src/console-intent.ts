import type { ConsoleReadCache, ConsoleQuery } from './console-read-cache';

/**
 * Bind to focus and pointerenter. Accept only the route's guarded importer and
 * its passive summary read. Never forward the event, URL, query or fragment.
 */
export function warmOnIntent<T>(options: {
  cache: ConsoleReadCache;
  allowed: () => boolean;
  load: () => Promise<unknown>;
  query: ConsoleQuery;
  summary: (signal: AbortSignal) => Promise<T>;
}): () => void {
  const { cache, allowed, load, query, summary } = options;
  let importing: Promise<unknown> | undefined;
  return (): void => {
    if (cache.disposed || !allowed()) return;
    importing ??= load().catch(() => {
      importing = undefined;
    });
    if (!cache.peek(query)) {
      // A foreground visit can join this read and handle any failure itself.
      void cache.read(query, summary).refresh.catch(() => undefined);
    }
  };
}
