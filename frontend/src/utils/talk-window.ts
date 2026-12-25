/**
 * Talk routes.
 *
 * Talk continues a conversation in place, inside the console, the way the
 * sessions list opens it. Every Talk entry point goes through
 * `openTalkWindow` so they all land on the same route. The `?window=1` form
 * (console chrome off) is kept for popups an older console opened.
 */
import { Router } from '../router';
import { SESSION_WINDOW_HEIGHT, SESSION_WINDOW_WIDTH } from './session-window';

import type { ManagedAgentSummary, RuntimeSessionSummary } from '../types';

/**
 * Default window size, shared with the session window launcher, which keys
 * windows by session rather than by agent.
 */
export const TALK_WINDOW_DEFAULT_WIDTH = SESSION_WINDOW_WIDTH;
export const TALK_WINDOW_DEFAULT_HEIGHT = SESSION_WINDOW_HEIGHT;

/** Below this the helper navigates instead: a phone has no second window. */
export const TALK_WINDOW_PHONE_MAX_WIDTH = 768;

const GEOMETRY_KEY_PREFIX = 'talk_window_';

export interface TalkWindowGeometry {
  width: number;
  height: number;
  left: number;
  top: number;
}

type AgentLike = Pick<ManagedAgentSummary, 'id'> &
  Partial<Pick<ManagedAgentSummary, 'display_name'>>;
type SessionLike = { id: string } | string | null | undefined;

function sessionIdOf(session: SessionLike): string | null {
  if (!session) return null;
  return typeof session === 'string' ? session : session.id || null;
}

export interface TalkWindowOptions {
  conversationId?: string;
  /** Reserve the desktop popup during a click; the caller navigates after starting. */
  deferNavigation?: boolean;
  /**
   * Which entry point opened this conversation ('dashboard-active-agents',
   * 'agent-detail-view', ...). It rides the URL as `?source=` and the composer
   * reports it as `requested_from` on every turn, so the audit trail still
   * says where an operator was standing when they talked to an agent.
   */
  sourceContext?: string | null;
}

/** The in-console route: no window flag, so the shell keeps its chrome. */
export function talkRoutePath(
  agentId: string,
  session?: SessionLike | RuntimeSessionSummary,
  options: TalkWindowOptions = {}
): string {
  if (options.conversationId)
    return `/console/flow-conversations/${encodeURIComponent(options.conversationId)}/talk`;
  const sessionId = sessionIdOf(session as SessionLike);
  const parts: string[] = [];
  if (sessionId) parts.push(`session=${encodeURIComponent(sessionId)}`);
  if (options.sourceContext) {
    parts.push(`source=${encodeURIComponent(options.sourceContext)}`);
  }
  const query = parts.length ? `?${parts.join('&')}` : '';
  return `/console/agents/${encodeURIComponent(agentId)}/talk${query}`;
}

/** The same route with the window flag, which strips the console chrome. */
export function talkWindowUrl(
  agentId: string,
  session?: SessionLike | RuntimeSessionSummary,
  options: TalkWindowOptions = {}
): string {
  const path = talkRoutePath(agentId, session, options);
  return `${path}${path.includes('?') ? '&' : '?'}window=1`;
}

export function talkWindowName(agentId: string): string {
  return `preloop-talk-${agentId}`;
}

export function talkWindowGeometryKey(agentId: string): string {
  return `${GEOMETRY_KEY_PREFIX}${agentId}`;
}

/**
 * Where this agent's window was last left. Anything unparseable or
 * out-of-range falls back to the default box, offset from the opener so a
 * fresh window never lands exactly on top of the console.
 */
export function readTalkWindowGeometry(agentId: string): TalkWindowGeometry {
  const fallback: TalkWindowGeometry = {
    width: TALK_WINDOW_DEFAULT_WIDTH,
    height: TALK_WINDOW_DEFAULT_HEIGHT,
    left: (window.screenX || 0) + 60,
    top: (window.screenY || 0) + 60,
  };
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(talkWindowGeometryKey(agentId));
  } catch {
    return fallback;
  }
  if (!raw) return fallback;
  try {
    const parsed = JSON.parse(raw) as Partial<TalkWindowGeometry>;
    const numeric = (value: unknown, min: number): number | null =>
      typeof value === 'number' && Number.isFinite(value) && value >= min
        ? Math.round(value)
        : null;
    const width = numeric(parsed.width, 320);
    const height = numeric(parsed.height, 320);
    if (width === null || height === null) return fallback;
    return {
      width,
      height,
      left: numeric(parsed.left, -10000) ?? fallback.left,
      top: numeric(parsed.top, -10000) ?? fallback.top,
    };
  } catch {
    return fallback;
  }
}

/** Called by the talk window itself on resize and before it unloads. */
export function saveTalkWindowGeometry(
  agentId: string,
  geometry: TalkWindowGeometry
): void {
  try {
    localStorage.setItem(
      talkWindowGeometryKey(agentId),
      JSON.stringify({
        width: Math.round(geometry.width),
        height: Math.round(geometry.height),
        left: Math.round(geometry.left),
        top: Math.round(geometry.top),
      })
    );
  } catch {
    // Private mode: the window simply opens at the default size next time.
  }
}

export function talkWindowFeatures(geometry: TalkWindowGeometry): string {
  return [
    'popup=yes',
    'noopener=no',
    `width=${Math.round(geometry.width)}`,
    `height=${Math.round(geometry.height)}`,
    `left=${Math.round(geometry.left)}`,
    `top=${Math.round(geometry.top)}`,
  ].join(',');
}

export function isPhoneViewport(): boolean {
  return (
    window.innerWidth > 0 && window.innerWidth < TALK_WINDOW_PHONE_MAX_WIDTH
  );
}

/** Test seam kept for older tests; no popups are tracked any more. */
export function resetTalkWindowsForTests(): void {}

export interface OpenTalkWindowResult {
  /**
   * 'navigated': the console moved to the Talk route in this tab.
   * 'deferred': the caller asked to navigate itself once its request lands.
   */
  outcome: 'navigated' | 'deferred';
  win: null;
}

/**
 * Continue a conversation in place: Talk is a console page, like the
 * sessions list it is opened from, so the back button returns there. The
 * `?window=1` route still renders for a popup opened by an older console, but
 * nothing opens a new popup.
 */
export function openTalkWindow(
  agent: AgentLike | string,
  session?: SessionLike | RuntimeSessionSummary,
  options: TalkWindowOptions = {}
): OpenTalkWindowResult {
  if (options.deferNavigation) return { outcome: 'deferred', win: null };
  const agentId = typeof agent === 'string' ? agent : agent.id;
  Router.go(talkRoutePath(agentId, session, options));
  return { outcome: 'navigated', win: null };
}

/** Longest subject a window title carries before it is cut. */
const TITLE_SUBJECT_MAX = 48;

/**
 * `<agent> · <subject>` for a Talk window (DESIGN.md "Talking to an
 * agent"). The subject is often the first prompt, which can carry absolute
 * paths from the operator's machine; those are replaced with an ellipsis so
 * they never reach the OS window list, and a long subject is cut at a word.
 */
export function talkWindowTitle(
  agentName: string,
  subject: string | null | undefined
): string {
  const cleaned = (subject || '')
    .replace(/(?:[A-Za-z]:\\|\/)(?:[^\s/\\]+[/\\])+[^\s/\\]*/g, '…')
    .replace(/(?:[A-Za-z]:\\)[^\s]*/g, '…')
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned) return `${agentName} · Talk`;
  let short = cleaned;
  if (short.length > TITLE_SUBJECT_MAX) {
    const cut = short.slice(0, TITLE_SUBJECT_MAX);
    const space = cut.lastIndexOf(' ');
    short = `${(space > 20 ? cut.slice(0, space) : cut).replace(/[\s,;:.]+$/, '')}…`;
  }
  return `${agentName} · ${short}`;
}
