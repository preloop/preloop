import type { TerminalLocation } from '../types';
import { cleanSessionSubject } from './session-subject';

type SessionTitleSource = {
  title?: string | null;
  first_prompt?: string | null;
  alias?: string | null;
  terminal_location?: Pick<
    TerminalLocation,
    'multiplexer' | 'tab_label'
  > | null;
};

/** Longest label kept, in characters, before it is cut. */
const LABEL_MAX = 64;

/** Absolute paths (POSIX or Windows) collapse to an ellipsis. */
function stripPaths(text: string): string {
  return text
    .replace(/(?:[A-Za-z]:\\|~?\/)(?:[^\s/\\]+[/\\])+[^\s/\\]*/g, '…')
    .replace(/[A-Za-z]:\\\S*/g, '…');
}

/**
 * The cleaned herdr tab label, or '' when there is none. Never a tab id, a
 * pane label, a terminal title or a workspace: only the reported tab label.
 */
export function sessionTabLabel(session: SessionTitleSource): string {
  const place = session.terminal_location;
  if (place?.multiplexer !== 'herdr' || typeof place.tab_label !== 'string')
    return '';
  const cleaned = stripPaths(
    place.tab_label.replace(
      /[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g,
      ''
    )
  )
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned || cleaned === '…') return '';
  const chars = Array.from(cleaned);
  return chars.length > LABEL_MAX
    ? chars.slice(0, LABEL_MAX - 1).join('') + '…'
    : cleaned;
}

/** Read the reported tab label only. Pane titles and inventory are private. */
export function sessionTitle(
  session: SessionTitleSource,
  fallback = 'Untitled session'
): string {
  const title =
    session.title?.trim() ||
    session.alias?.trim() ||
    cleanSessionSubject(session.first_prompt) ||
    fallback;
  const tab = sessionTabLabel(session);
  return tab ? tab + ' · ' + title : title;
}

/** A short stable id that tells two sessions with the same title apart. */
export function sessionShortId(id: string): string {
  const compact = id.replace(/^thread-/, '').replace(/[^A-Za-z0-9]/g, '');
  return 'S-' + compact.slice(0, 4).toUpperCase();
}

/**
 * The window and switcher title of a session:
 * `<tab label> · <title> · <agent> · S-xxxx · <brand>`. Paths never reach the
 * operating system's window list and the title is bounded.
 */
export function sessionDocumentTitle(
  session: SessionTitleSource & { id: string },
  agent: string | null | undefined,
  brand = 'Preloop'
): string {
  const title = stripPaths(sessionTitle(session)).replace(/\s+/g, ' ').trim();
  const chars = Array.from(title);
  const short =
    chars.length > 96 ? chars.slice(0, 95).join('').trimEnd() + '…' : title;
  return [short, agent?.trim() || null, sessionShortId(session.id), brand]
    .filter(Boolean)
    .join(' · ');
}
