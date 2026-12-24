import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';

/**
 * Pages learn about changes from live messages. Whatever happened while the
 * connection was down was sent to nobody, so a page that only listens stays
 * wrong until the next message. This is the one place that notices the gap.
 */
export const returnTiming = {
  /** Lets the connection sign in and subscribe before the pages read. */
  settle: 500,
  /** A deploy drops every open console at once. They read over this long. */
  spread: 2_500,
  /** A connection that keeps dropping causes at most one round per this. */
  floor: 10_000,
  /** A tab left for less than this has missed nothing worth a read. */
  away: 30_000,
  /** Shorter interruptions are not worth telling anybody. */
  notice: 5_000,
};

interface Reader {
  read: () => void;
  since: number;
}

const readers = new Set<Reader>();
const watchers = new Set<() => void>();
const socket = unifiedWebSocketManager;

let live = socket.getState() === ConnectionState.CONNECTED;
let lostAt: number | undefined;
/** A tab opened in the background never fires the hide event. */
let hiddenAt: number | undefined = document.hidden ? Date.now() : undefined;
/** When a round became due. Pages that load after it have nothing to miss. */
let dueAt: number | undefined;
let lastRound = -Infinity;
let timer: number | undefined;
let noticeTimer: number | undefined;
let paused = false;

function setPaused(value: boolean): void {
  if (paused === value) return;
  paused = value;
  for (const changed of watchers) changed();
}

function plan(delay: number): void {
  window.clearTimeout(timer);
  dueAt ??= Date.now();
  timer = window.setTimeout(
    () => {
      timer = undefined;
      const due = dueAt ?? 0;
      dueAt = undefined;
      lastRound = Date.now();
      for (const reader of [...readers])
        if (reader.since <= due) {
          try {
            reader.read();
          } catch (error) {
            console.error('Could not read again after a gap:', error);
          }
        }
    },
    Math.max(delay, lastRound + returnTiming.floor - Date.now())
  );
}

const jitter = (): number =>
  returnTiming.settle + Math.random() * returnTiming.spread;

socket.onStateChange((state) => {
  const now = state === ConnectionState.CONNECTED;
  if (now === live) return;
  live = now;
  if (!now) {
    // Signing out closes the connection on purpose: nobody waits for it.
    if (state === ConnectionState.DISCONNECTED) return forget();
    lostAt = Date.now();
    // A round that has not started waits for the next connection.
    window.clearTimeout(timer);
    noticeTimer = window.setTimeout(() => setPaused(true), returnTiming.notice);
    return;
  }
  window.clearTimeout(noticeTimer);
  setPaused(false);
  // The first connection follows each page's own first read.
  if (lostAt === undefined && dueAt === undefined) return;
  lostAt = undefined;
  dueAt = Date.now();
  if (!document.hidden) plan(jitter());
});

function forget(): void {
  lostAt = dueAt = undefined;
  window.clearTimeout(timer);
  window.clearTimeout(noticeTimer);
  setPaused(false);
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    hiddenAt = Date.now();
    return;
  }
  const away = hiddenAt === undefined ? 0 : Date.now() - hiddenAt;
  hiddenAt = undefined;
  // Without a connection the read would be out of date again at once.
  if (lostAt !== undefined) return;
  if (dueAt !== undefined || away >= returnTiming.away) {
    dueAt ??= Date.now();
    // One person looks at one tab: nothing to spread.
    plan(0);
  }
});

/**
 * Read again after the live connection came back, or when a tab that was in
 * the background is opened.
 *
 * The read is a passive one: it must keep scroll, selection and typed text,
 * and may not move what a person is reading. Use the same path as the page's
 * live messages.
 *
 * @returns A function that stops listening.
 */
export function onLiveReturn(read: () => void): () => void {
  const reader = { read, since: Date.now() };
  readers.add(reader);
  return () => void readers.delete(reader);
}

/** Whether live updates have been away long enough to say so. */
export function livePaused(): boolean {
  return paused;
}

/** @returns A function that stops listening. */
export function onLivePaused(changed: () => void): () => void {
  watchers.add(changed);
  return () => void watchers.delete(changed);
}

/** Back to a fresh page with a working connection. Tests only. */
export function resetLiveReturnForTest(): void {
  forget();
  live = socket.getState() === ConnectionState.CONNECTED;
  hiddenAt = document.hidden ? Date.now() : undefined;
  lastRound = -Infinity;
}
