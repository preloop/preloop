/** Scope-local data for the Sessions collection and reader. No page lifecycle. */
import {
  querySessions,
  readSessionTurns,
  resolveSession,
  sessionViews,
  SessionReadError,
  type ReaderTurn,
  type SavedSessionView,
  type SessionPage,
  type SessionQuery,
  type SessionRow,
  type TurnPosition,
  type TurnTarget,
  type TurnWindow,
} from './session-reader-api';
import { sessionTitle } from './utils/session-title';

export interface SessionScope {
  account: string;
  signedIn: string;
  effectiveUser: string;
  accessRevision: string;
  scope: string;
}

type ReadResult = SessionPage | SessionRow | TurnWindow;
interface Cached<T> {
  value: T;
  receivedAt: number;
}

interface Load<T> {
  cached?: Cached<T>;
  fresh: Promise<T>;
}

interface Pending {
  key: string;
  controller: AbortController;
  fresh: Promise<ReadResult>;
}

function cancelled(): DOMException {
  return new DOMException('Session request superseded', 'AbortError');
}

/** One instance per reader. Change scope before rendering any new account. */
export class SessionReads {
  private scopeKey = '';
  private turnTarget = '';
  private readonly cache = new Map<string, Cached<ReadResult>>();
  private readonly pending = new Map<string, Pending>();

  constructor(scope: SessionScope) {
    this.setScope(scope);
  }

  setScope(scope: SessionScope): void {
    const next = JSON.stringify(scope);
    if (next === this.scopeKey) return;
    this.clear();
    this.scopeKey = next;
  }

  clear(): void {
    for (const entry of this.pending.values()) entry.controller.abort();
    this.pending.clear();
    this.cache.clear();
  }

  private read<T extends ReadResult>(
    channel: string,
    params: unknown,
    load: (signal: AbortSignal) => Promise<T>,
    delay = 0
  ): Load<T> {
    const key = JSON.stringify([this.scopeKey, channel, params]);
    const cached = this.cache.get(key) as Cached<T> | undefined;
    const previous = this.pending.get(channel);
    if (previous?.key === key)
      return { cached, fresh: previous.fresh as Promise<T> };
    previous?.controller.abort();
    const controller = new AbortController();
    const signal = controller.signal;
    const fresh = (async (): Promise<T> => {
      try {
        if (delay)
          await new Promise<void>((resolve, reject) => {
            const timer = window.setTimeout(resolve, delay);
            signal.addEventListener(
              'abort',
              () => {
                window.clearTimeout(timer);
                reject(cancelled());
              },
              { once: true }
            );
          });
        const value = await load(signal);
        if (signal.aborted) throw cancelled();
        this.cache.delete(key);
        this.cache.set(key, { value, receivedAt: Date.now() });
        if (this.cache.size > 12)
          this.cache.delete(this.cache.keys().next().value!);
        return value;
      } catch (error) {
        if (signal.aborted) throw cancelled();
        if (
          error instanceof SessionReadError &&
          [401, 403, 404].includes(error.status)
        )
          this.clear();
        throw error;
      } finally {
        if (this.pending.get(channel)?.controller === controller)
          this.pending.delete(channel);
      }
    })();
    this.pending.set(channel, { key, controller, fresh });
    return { cached, fresh };
  }

  list(query: SessionQuery, delayMs = 0): Load<SessionPage> {
    return this.read(
      query.count_only ? 'count' : 'list',
      query,
      (signal) => querySessions(query, signal),
      delayMs
    );
  }

  summary(id: string): Load<SessionRow> {
    return this.read('summary', id, (signal) => resolveSession(id, signal));
  }

  turns(target: TurnTarget, position?: TurnPosition): Load<TurnWindow> {
    const nextTarget = JSON.stringify(target);
    if (this.turnTarget !== nextTarget) {
      for (const [channel, entry] of this.pending) {
        if (channel.startsWith('turns:')) entry.controller.abort();
      }
      this.turnTarget = nextTarget;
    }
    const channel =
      position && 'changed_since' in position
        ? 'delta'
        : position && 'count_only' in position
          ? 'count'
          : 'window';
    return this.read('turns:' + channel, [target, position], (signal) =>
      readSessionTurns(target, position, signal)
    );
  }
}

/** Match only rows already authorized in the current scope while search waits. */
export function matchSessionNames(
  rows: SessionRow[],
  text: string
): SessionRow[] {
  const needle = text.trim().toLocaleLowerCase();
  return rows.filter((row) =>
    [sessionTitle(row), row.agent_name].some((value) =>
      value?.toLocaleLowerCase().includes(needle)
    )
  );
}

/** A bound runtime replaces its typed thread alias in place. */
export function mergeSessions(
  rows: SessionRow[],
  additions: SessionRow[]
): SessionRow[] {
  const indexed = new Map<string, SessionRow>();
  for (const row of [...rows, ...additions]) {
    const key = row.conversation_id ? 'thread-' + row.conversation_id : row.id;
    if (indexed.get(key)?.runtime_session_id && !row.runtime_session_id)
      continue;
    indexed.set(key, row);
  }
  return [...indexed.values()];
}

/** Replace changed turns by id. Keep loaded context separate from the live tail. */
export function mergeTurns(
  window: TurnWindow,
  incoming: TurnWindow,
  prepend = false
): TurnWindow {
  if (incoming.reset) return incoming;
  if (
    incoming.watermark < window.watermark ||
    (incoming.watermark === window.watermark &&
      incoming.latest_seq < window.latest_seq)
  )
    return window;
  const indexed = new Map<string, ReaderTurn>();
  if (prepend) for (const turn of incoming.items) indexed.set(turn.id, turn);
  for (const turn of window.items) indexed.set(turn.id, turn);
  for (const turn of incoming.items) indexed.set(turn.id, turn);
  // Preserve the server's message-index order on tied timestamps.
  const items = [...indexed.values()].sort((a, b) =>
    a.turn != null && b.turn != null
      ? a.turn - b.turn
      : Date.parse(a.timestamp) - Date.parse(b.timestamp)
  );
  const kept = prepend ? items.slice(0, 150) : items.slice(-150);
  const cursor = (turn: ReaderTurn): string => String(turn.turn ?? turn.id);
  return {
    ...incoming,
    items: kept,
    next_before: prepend
      ? incoming.next_before
      : items.length > kept.length
        ? cursor(kept[0])
        : window.next_before,
    next_after: !prepend
      ? incoming.next_after
      : items.length > kept.length
        ? cursor(kept[kept.length - 1])
        : window.next_after,
  };
}

/** Apply a provisional label only. Visibility always comes from the server. */
export async function renameSessionView(
  view: SavedSessionView,
  name: string,
  display: (value: SavedSessionView) => void
): Promise<void> {
  display({ ...view, name });
  try {
    display(await sessionViews.update(view.id, { name }));
  } catch (error) {
    display(view);
    throw error;
  }
}
