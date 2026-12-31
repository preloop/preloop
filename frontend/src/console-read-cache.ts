import { isTokenRefresh, onApiCachesInvalidated } from './api';

/** One verified identity and permission revision for the lifetime of a cache. */
export interface ConsoleScope {
  readonly person: string;
  readonly effectivePerson: string;
  readonly account: string;
  readonly scope: string;
  readonly accessRevision: string;
}

/** Use public identifiers and structured predicates only. Never pass a request URL. */
export interface ConsoleQuery {
  resource: string;
  filters?: Readonly<
    Record<string, string | number | boolean | readonly string[]>
  >;
  range?: string;
  sort?: string;
  cursor?: string | null;
}

export interface SavedRead<T> {
  value: T;
  savedAt: number;
}

interface Entry {
  resource: string;
  saved?: SavedRead<unknown>;
  pending?: Promise<unknown>;
  controller?: AbortController;
  observers: number;
  /** Something changed after the read in flight had started. */
  outdated?: boolean;
  /** The read under way was started ahead of a visit. */
  ahead?: boolean;
  /** Started for a part of this page that is not on screen yet, at this time. */
  begun?: number;
}

/** How long an answer waits for the part of the page it was read for. */
const BEGUN_MS = 5_000;

export function sameScope(a: ConsoleScope, b: ConsoleScope): boolean {
  return (
    a.person === b.person &&
    a.effectivePerson === b.effectivePerson &&
    a.account === b.account &&
    a.scope === b.scope &&
    a.accessRevision === b.accessRevision
  );
}

/**
 * A refused optional section, such as the waiting-work summary. It carries
 * no status, so the cache keeps the scope: the page stays usable and only the
 * section is left out. The section's earlier answer is forgotten, so it is
 * never painted again for a person who may no longer see it. A 401 still ends
 * the scope.
 */
export class SectionRefused extends Error {}

/** The refusal of a read that no page had asked for yet. */
class AheadRefused extends SectionRefused {}
const aheadLoads = new WeakSet<object>();

/**
 * Load ahead of a visit. Nobody asked for this read, so a refusal of it must
 * not end the scope. A page that joined it asks again with its own loader, so
 * it always meets its own refusal (see `ConsoleReadCache.read`).
 */
export function aheadOfVisit<T>(
  load: (signal: AbortSignal) => Promise<T>
): (signal: AbortSignal) => Promise<T> {
  const ahead = async (signal: AbortSignal): Promise<T> => {
    try {
      return await load(signal);
    } catch (error) {
      if (readStatus(error) === 403) throw new AheadRefused();
      throw error;
    }
  };
  aheadLoads.add(ahead);
  return ahead;
}

export function readStatus(error: unknown): number | undefined {
  return (error as { status?: number } | null)?.status;
}

/**
 * The frame owns one cache per resolved scope. Dispose before switching scope,
 * impersonating or applying a new access revision. A disposed cache cannot be
 * repopulated by a dangling event handler. Store only safe projected values.
 */
export class ConsoleReadCache {
  readonly scope: ConsoleScope;
  /** A changed navigation mask can retire this cache before the next
   * membership is known. Completion alone never grants access. */
  permissionCheck?: Promise<ConsoleReadCache | undefined>;
  private readonly entries = new Map<string, Entry>();
  private readonly lifetime = new AbortController();
  private readonly unsubscribe: () => void;

  constructor(
    scope: ConsoleScope,
    private readonly capacity = 128
  ) {
    if (!Number.isSafeInteger(capacity) || capacity < 1)
      throw new RangeError('Invalid cache capacity');
    this.scope = Object.freeze({ ...scope });
    // API cache invalidation (a token refresh included) drops the saved
    // reads but keeps the cache and every pending read: a refresh runs inside
    // the 401'd request, which retries on the same signal. A mounted list
    // stays bound. A new
    // identity or sign-out disposes it; the shell also disposes it on any
    // scope, impersonation or access revision change.
    const stopInvalidate = onApiCachesInvalidated(() => this.dropSaved());
    const onAuth = (event: Event): void => {
      if (!isTokenRefresh(event)) this.dispose();
    };
    window.addEventListener('auth-change', onAuth);
    this.unsubscribe = () => {
      stopInvalidate();
      window.removeEventListener('auth-change', onAuth);
    };
  }

  get disposed(): boolean {
    return this.lifetime.signal.aborted;
  }

  onDispose(reset: () => void): () => void {
    const signal = this.lifetime.signal;
    if (signal.aborted) reset();
    else signal.addEventListener('abort', reset, { once: true });
    return () => signal.removeEventListener('abort', reset);
  }

  dispose(): void {
    if (this.disposed) return;
    this.unsubscribe();
    this.invalidate();
    this.lifetime.abort();
  }

  /**
   * Forget saved values without aborting pending reads. A read in flight
   * belongs to the same person and still saves its result.
   */
  dropSaved(): void {
    for (const [key, entry] of this.entries) {
      if (entry.pending) entry.saved = undefined;
      else this.entries.delete(key);
    }
  }

  /**
   * Something changed elsewhere: forget the saved values, but let a read in
   * flight finish. Its result goes to whoever waits for it and is not kept,
   * because it may show what was withheld meanwhile. Use `invalidate` only for
   * a change made here.
   */
  expire(...resources: string[]): void {
    for (const [key, entry] of this.entries)
      if (resources.includes(entry.resource)) {
        if (entry.pending) {
          entry.saved = undefined;
          entry.outdated = true;
        } else this.entries.delete(key);
      }
  }

  /** A value read since the last `expire`, for a passive reader to reuse. */
  fresh<T>(query: ConsoleQuery, maxAge: number): T | undefined {
    const saved = this.peek<T>(query);
    return saved && Date.now() - saved.savedAt < maxAge
      ? saved.value
      : undefined;
  }

  /** A direct shortcut starts with new pages and counts in this resource family. */
  invalidateList(resource: string): void {
    const matching = new Set(
      [...this.entries.values()]
        .map((entry) => entry.resource)
        .filter((id) => id === resource || id.startsWith(resource + '.'))
    );
    if (matching.size) this.invalidate(...matching);
  }

  /** Invalidate the affected list, count, detail and Home resources together. */
  invalidate(...resources: string[]): void {
    for (const [key, entry] of this.entries) {
      if (!resources.length || resources.includes(entry.resource)) {
        this.entries.delete(key);
        entry.controller?.abort();
      }
    }
  }

  private key({
    resource,
    filters,
    range,
    sort,
    cursor,
  }: ConsoleQuery): string {
    // The map belongs exclusively to this.scope, never to the browser or a URL.
    return JSON.stringify([
      resource,
      Object.keys(filters ?? {})
        .sort()
        .map((k) => [k, filters![k]]),
      range,
      sort,
      cursor,
    ]);
  }

  peek<T>(query: ConsoleQuery): SavedRead<T> | undefined {
    const key = this.key(query);
    const entry = this.entries.get(key);
    if (!entry) return;
    this.entries.delete(key);
    this.entries.set(key, entry);
    return entry.saved as SavedRead<T> | undefined;
  }

  /** Join an opening page read without consuming the page's first answer. */
  joinBegun<T>(
    query: ConsoleQuery,
    signal?: AbortSignal
  ): Promise<T> | undefined {
    signal?.throwIfAborted();
    const entry = this.entries.get(this.key(query));
    if (!entry || entry.begun === undefined || entry.outdated) return;
    if (entry.pending) {
      this.observe(entry, signal);
      return entry.pending as Promise<T>;
    }
    if (
      entry.saved &&
      entry.saved.savedAt >= entry.begun &&
      Date.now() - entry.begun < BEGUN_MS
    )
      return Promise.resolve(entry.saved.value as T);
  }

  /** Cancel a shared request only after the last interested view leaves. */
  private observe(entry: Entry, signal?: AbortSignal): void {
    const controller = entry.controller!;
    entry.observers++;
    if (!signal) return;
    signal.addEventListener(
      'abort',
      () => {
        entry.observers--;
        if (!entry.observers) {
          controller.abort();
          entry.pending = undefined;
        }
      },
      { once: true, signal: controller.signal }
    );
  }

  /**
   * Start a read for a part of the opening page that mounts a moment later.
   * That part's own `read` joins it, or takes its answer without asking again.
   * Only the first reader does. A refusal is met by that reader.
   *
   * @returns The answer, for a second use of it by the page itself.
   */
  begin<T>(
    query: ConsoleQuery,
    load: (signal: AbortSignal) => Promise<T>,
    observer?: AbortSignal
  ): Promise<T> | undefined {
    if (this.disposed || observer?.aborted) return;
    const { refresh } = this.read(query, load, observer);
    const entry = this.entries.get(this.key(query));
    if (entry) entry.begun = Date.now();
    refresh.catch(() => undefined);
    return refresh;
  }

  /** Paint hit synchronously. All observers share the same background refresh. */
  read<T>(
    query: ConsoleQuery,
    load: (signal: AbortSignal) => Promise<T>,
    observer?: AbortSignal
  ): {
    hit?: SavedRead<T>;
    refresh: Promise<T>;
  } {
    this.lifetime.signal.throwIfAborted();
    observer?.throwIfAborted();
    const key = this.key(query);
    const hit = this.peek<T>(query);
    const entry: Entry = this.entries.get(key) ?? {
      resource: query.resource,
      observers: 0,
    };
    const begun = entry.begun;
    entry.begun = undefined;
    if (
      !entry.pending &&
      hit &&
      !entry.outdated &&
      begun !== undefined &&
      hit.savedAt >= begun &&
      Date.now() - begun < BEGUN_MS
    )
      return { hit, refresh: Promise.resolve(hit.value) };
    if (entry.pending) {
      this.observe(entry, observer);
      const pending = entry.pending as Promise<T>;
      if (!entry.ahead) return { hit, refresh: pending };
      const refresh = pending.catch((error) => {
        if (!(error instanceof AheadRefused)) throw error;
        return this.read(query, load, observer).refresh;
      });
      return { hit, refresh };
    }
    if (!this.entries.has(key) && this.entries.size >= this.capacity) {
      const oldest = this.entries.keys().next().value!;
      this.entries.get(oldest)?.controller?.abort();
      this.entries.delete(oldest);
    }
    this.entries.set(key, entry);
    const controller = new AbortController();
    entry.controller = controller;
    entry.outdated = false;
    entry.ahead = aheadLoads.has(load);
    entry.observers = 0;
    this.observe(entry, observer);
    const refresh = (async (): Promise<T> => {
      try {
        const value = await Promise.resolve().then(() => {
          controller.signal.throwIfAborted();
          return load(controller.signal);
        });
        controller.signal.throwIfAborted();
        if (!entry.outdated) entry.saved = { value, savedAt: Date.now() };
        return value;
      } catch (error) {
        controller.signal.throwIfAborted();
        if ([401, 403].includes(readStatus(error) ?? 0)) this.dispose();
        if (error instanceof SectionRefused) entry.saved = undefined;
        throw error;
      } finally {
        if (entry.controller === controller) {
          entry.pending = undefined;
          entry.controller = undefined;
          if (!entry.saved && this.entries.get(key) === entry)
            this.entries.delete(key);
        }
        controller.abort();
      }
    })();
    entry.pending = refresh;
    return { hit, refresh };
  }
}
