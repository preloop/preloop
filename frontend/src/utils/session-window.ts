import type { SessionRow } from '../session-reader-api';
import type { RuntimeSessionSummary } from '../types';

/**
 * Session case addresses, independent session windows and the hints that keep
 * every copy of one session in step.
 *
 * A session opens at `/console/sessions/:id?mode=live`. The same address with
 * `window=1` drops the console bars, so a bookmark, a reload or the browser's
 * restore reads the exact session again. Each session gets its own window,
 * named by account and session id: opening it again focuses that window
 * without reloading it, and sessions of one or more agents coexist.
 */

export type SessionMode = 'live' | 'replay' | 'optimize';

/** Standalone history has no live tail. Hosted-only threads have no Replay. */
export function sessionEntryMode(
  row: SessionRow | RuntimeSessionSummary
): SessionMode {
  if ('activity_status' in row)
    return row.activity_status === 'ended' ? 'replay' : 'live';
  return row.state === 'ended' && row.runtime_session_id ? 'replay' : 'live';
}

export const SESSION_MODES: readonly SessionMode[] = [
  'live',
  'replay',
  'optimize',
];

/** The size requested for a session window, clamped to the screen. */
export const SESSION_WINDOW_WIDTH = 640;
export const SESSION_WINDOW_HEIGHT = 800;

/** Below this a session opens full screen in this tab, never in a popup. */
export const SESSION_NARROW_QUERY = '(max-width: 767px)';

/** Turn ids are opaque server ids. Anything else is dropped from a link. */
const TURN_ID = /^[A-Za-z0-9_.:-]{1,200}$/;

export function validTurnId(turn: string | null | undefined): string | null {
  return turn && TURN_ID.test(turn) ? turn : null;
}

export interface SessionLinkOptions {
  mode?: SessionMode;
  turn?: string | null;
  /** Window chrome: no sidebar, top or bottom bar. */
  popup?: boolean;
  requests?: boolean;
  /** Focus the Live composer once the case admits it (old Talk links). */
  compose?: boolean;
}

/**
 * The case address. Ordinary session links never inherit a collection's
 * search text; only id, mode and position travel.
 */
export function sessionCaseHref(
  id: string,
  options: SessionLinkOptions = {}
): string {
  const params = new URLSearchParams();
  if (options.popup) params.set('window', '1');
  params.set('mode', options.mode ?? 'live');
  if (options.requests && (!options.mode || options.mode === 'live'))
    params.set('replay', 'timeline');
  const turn = validTurnId(options.turn);
  if (turn) params.set('turn', turn);
  if (options.compose) params.set('compose', '1');
  return '/console/sessions/' + encodeURIComponent(id) + '?' + params;
}

/** Ordinary session links never inherit a collection's search text. */
export function sessionHref(
  id: string,
  turn?: string | null,
  popup = false
): string {
  return sessionCaseHref(id, { turn, popup });
}

/** Copy link allowlists id, mode and position. */
export function sessionCopyLink(
  id: string,
  mode: SessionMode,
  turn?: string | null
): string {
  return location.origin + sessionCaseHref(id, { mode, turn });
}

export function sessionWindowName(account: string, id: string): string {
  return 'preloop-session-' + account + '-' + id;
}

/** What the case reads from its address. */
export interface SessionCaseQuery {
  mode: SessionMode;
  /** Requests granularity inside Live (old `replay=timeline`). */
  requests: boolean;
  turn: string | null;
  window: boolean;
  compose: boolean;
}

/**
 * Accept today's and older query forms. `mode=talk` focuses the composer,
 * `mode=watch` is Live. The old `replay=` values map to modes: conversation
 * and chat to Live, timeline to Requests within Live.
 */
export function parseSessionCaseQuery(search: string): SessionCaseQuery {
  const params = new URLSearchParams(search);
  const raw = params.get('mode');
  const replay = params.get('replay');
  let mode: SessionMode = 'live';
  const requests = (!raw || raw === 'live') && replay === 'timeline';
  let compose = params.get('compose') === '1';
  if (raw === 'replay' || raw === 'optimize' || raw === 'live') mode = raw;
  else if (raw === 'talk') compose = true;
  else if (!raw && replay) {
    if (replay === 'replay' || replay === 'optimize') mode = replay;
  }
  return {
    mode,
    requests,
    turn: validTurnId(params.get('turn')),
    window: params.get('window') === '1',
    compose,
  };
}

/**
 * Where an old Talk address goes in the new console: the case in Live with
 * the composer focused. Returns null when there is no session to pin (the
 * Talk page then resolves the latest session or offers New session).
 */
export function talkAliasTarget(
  pathname: string,
  search: string,
  hash = ''
): string | null {
  const params = new URLSearchParams(search);
  let id: string | null = null;
  const agent = /^\/console\/agents\/[^/]+\/talk\/?$/.exec(pathname);
  if (agent) id = params.get('session');
  const hosted = /^\/console\/flow-conversations\/([^/]+)\/talk\/?$/.exec(
    pathname
  );
  if (hosted) id = 'thread-' + decodeURIComponent(hosted[1]!);
  if (!id || !/^[A-Za-z0-9_.:-]{1,200}$/.test(id)) return null;
  // Keep the rest of the query (filters, positions) and the fragment;
  // rewrite only what the case reads, validated.
  const target = new URLSearchParams(params);
  target.delete('session');
  target.delete('q');
  target.delete('searchRef');
  target.delete('mode');
  target.delete('replay');
  if (target.get('window') !== '1') target.delete('window');
  target.set('mode', 'live');
  const turn = validTurnId(params.get('turn'));
  if (turn) target.set('turn', turn);
  else target.delete('turn');
  target.set('compose', '1');
  const source = params.get('source');
  if (!source || !/^[a-z0-9-]{1,64}$/.test(source)) target.delete('source');
  return '/console/sessions/' + encodeURIComponent(id) + '?' + target + hash;
}

const windows = new Map<string, Window>();

function stillShowing(popup: Window, id: string): boolean {
  try {
    const url = new URL(popup.location.href);
    if (url.href === 'about:blank') return true;
    if (url.origin !== location.origin) return false;
    if (url.pathname === '/console/sessions/' + encodeURIComponent(id))
      return true;
    if (
      url.pathname === '/console/sessions' ||
      url.pathname === '/console/runtime-sessions'
    )
      return url.searchParams.get('sessionId') === id;
    return (
      id.startsWith('thread-') &&
      url.pathname === '/console/flow-conversations/' + id.slice(7) + '/talk'
    );
  } catch {
    // The person may have navigated the window to a different origin.
    return false;
  }
}

/**
 * How an Open in window gesture ended:
 * `window` a named popup opened or was refocused, `tab` popups were blocked
 * and a tab opened, `link` both were blocked and the link stays in place,
 * `narrow` the ordinary link opens the page full screen in this tab, and
 * `browser` a modified click left to the browser.
 */
export type SessionWindowOutcome =
  'window' | 'tab' | 'link' | 'narrow' | 'browser';

/**
 * Open or refocus a session's own window. Call synchronously on the link
 * gesture. Modified links are left to the browser. Opening never takes
 * control and never reloads a window that already shows this session.
 */
export function openSessionWindow(
  event: MouseEvent,
  account: string,
  id: string,
  options: Pick<
    SessionLinkOptions,
    'mode' | 'turn' | 'requests' | 'compose'
  > = {}
): SessionWindowOutcome {
  if (
    event.defaultPrevented ||
    event.button ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  )
    return 'browser';
  if (matchMedia(SESSION_NARROW_QUERY).matches) return 'narrow';
  const name = sessionWindowName(account, id);
  for (const [key, ref] of windows) if (ref.closed) windows.delete(key);
  let popup = windows.get(name);
  if (popup && !stillShowing(popup, id)) {
    windows.delete(name);
    popup = undefined;
  }
  let outcome: SessionWindowOutcome = 'window';
  if (!popup) {
    const href = sessionCaseHref(id, { ...options, popup: true });
    const width = Math.min(
      screen.availWidth || SESSION_WINDOW_WIDTH,
      SESSION_WINDOW_WIDTH
    );
    const height = Math.min(
      screen.availHeight || SESSION_WINDOW_HEIGHT,
      SESSION_WINDOW_HEIGHT
    );
    popup =
      window.open(href, name, `popup,width=${width},height=${height}`) ??
      undefined;
    if (!popup) {
      popup = window.open(href, '_blank') ?? undefined;
      outcome = 'tab';
    }
    if (!popup) return 'link'; // The ordinary link is still usable in this tab.
    windows.set(name, popup);
  }
  event.preventDefault();
  popup.focus();
  return outcome;
}

/** Test seam: forget tracked windows. */
export function resetSessionWindowsForTests(): void {
  windows.clear();
}

/**
 * A hint that a session changed. Only the scoped id and a revision travel:
 * every copy then reads the turns and the controller from the server.
 */
export interface SessionHint {
  id: string;
  revision: string;
  kind: 'send' | 'release' | 'claim' | 'access';
}

function hintChannelName(account: string): string {
  return 'preloop-session-hints-' + account;
}

function isHint(value: unknown): value is SessionHint {
  const hint = value as SessionHint | null;
  return (
    !!hint &&
    typeof hint.id === 'string' &&
    typeof hint.revision === 'string' &&
    ['send', 'release', 'claim', 'access'].includes(hint.kind)
  );
}

/**
 * Keeps one window's copy of a session in step with the others.
 *
 * Follow position, draft, unread count and mode stay local. A hint for this
 * session (or a focus, reconnect or visibility change) asks the case to
 * reread. Hints for another session are ignored. Closing a window never
 * releases control.
 */
export class SessionSync {
  private channel: BroadcastChannel | null = null;
  private readonly onFocus = (): void => this.onRefresh('focus');
  private readonly onOnline = (): void => this.onRefresh('reconnect');
  private readonly onVisible = (): void => {
    if (document.visibilityState === 'visible') this.onRefresh('visible');
  };

  constructor(
    private readonly account: string,
    private readonly id: string,
    private readonly onHint: (hint: SessionHint) => void,
    private readonly onRefresh: (
      reason: 'focus' | 'reconnect' | 'visible'
    ) => void
  ) {
    if (typeof BroadcastChannel !== 'undefined') {
      try {
        this.channel = new BroadcastChannel(hintChannelName(account));
        this.channel.onmessage = (event: MessageEvent) => {
          if (isHint(event.data) && event.data.id === this.id)
            this.onHint(event.data);
        };
      } catch {
        this.channel = null;
      }
    }
    window.addEventListener('focus', this.onFocus);
    window.addEventListener('online', this.onOnline);
    document.addEventListener('visibilitychange', this.onVisible);
  }

  /** Tell the other copies of this session to reread. */
  post(kind: SessionHint['kind'], revision: string): void {
    this.channel?.postMessage({ id: this.id, revision, kind });
  }

  close(): void {
    this.channel?.close();
    this.channel = null;
    window.removeEventListener('focus', this.onFocus);
    window.removeEventListener('online', this.onOnline);
    document.removeEventListener('visibilitychange', this.onVisible);
  }

  get accountId(): string {
    return this.account;
  }
}
