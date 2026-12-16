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
  const place = session.terminal_location;
  if (place?.multiplexer !== 'herdr' || typeof place.tab_label !== 'string')
    return title;
  const tab = Array.from(
    place.tab_label
      .replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, '')
      .trim()
  )
    .slice(0, 256)
    .join('');
  return tab ? tab + ' · ' + title : title;
}
