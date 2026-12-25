import { visibleLine } from './visible-text';

/** How many arguments Home shows before it summarises the rest. */
export const HOME_ARGUMENTS = 3;
/** The longest single value Home shows before it shortens it. */
const HOME_VALUE_LENGTH = 60;

/**
 * The first few arguments, each shortened, and how many were left out. Home
 * uses it so one request with forty arguments does not fill the briefing.
 */
export function argumentSummary(
  args: Record<string, unknown>,
  limit = HOME_ARGUMENTS
): { line: string; hidden: number; shortened: boolean } {
  const entries = Object.entries(args ?? {}).filter(
    ([, value]) => value !== null && value !== undefined
  );
  let shortened = false;
  const line = entries
    .slice(0, limit)
    .map(([key, value]) => {
      let text =
        typeof value === 'object'
          ? JSON.stringify(value)
          : String(value) || 'empty';
      // A line break or a hidden character would not read as it is.
      const line = visibleLine(text);
      if (line !== text) {
        text = line;
        shortened = true;
      }
      if (text.length > HOME_VALUE_LENGTH) {
        text = text.slice(0, HOME_VALUE_LENGTH - 1) + '…';
        shortened = true;
      }
      const name = visibleLine(key);
      if (name !== key) shortened = true;
      return `${name}: ${text}`;
    })
    .join(' · ');
  return { line, hidden: Math.max(0, entries.length - limit), shortened };
}
