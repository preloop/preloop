/**
 * Write out characters that hide text or turn it around.
 *
 * An agent chooses the text of its call. A character that is drawn as nothing,
 * or that reverses what follows, makes a command read as another one. The rules
 * are those of `backend/preloop/utils/visible_text.py`, and the list is written
 * from it.
 *
 * Use it where text is drawn and nowhere else: what goes back to the server, a
 * filter or a link keeps the text as it came.
 */

import { HIDDEN_RANGES } from '../generated/hidden-characters';

const JOINER = 0x200d;

const isHidden = (code: number): boolean =>
  HIDDEN_RANGES.some(([first, last]) => first <= code && code <= last);
const isSelector = (code: number): boolean => 0xfe00 <= code && code <= 0xfe0f;

/** Arabic to Sinhala, Myanmar, Khmer and Mongolian. */
const isJoiningLetter = (code: number): boolean =>
  ((code >= 0x0600 && code <= 0x0dff) ||
    (code >= 0x1000 && code <= 0x109f) ||
    (code >= 0x1780 && code <= 0x18af)) &&
  !isHidden(code) &&
  /[\p{L}\p{Mn}\p{Mc}]/u.test(String.fromCodePoint(code));

const isSymbol = (code: number): boolean =>
  code >= 0x2190 &&
  !isHidden(code) &&
  /[\p{So}\p{Sk}\p{Sm}]/u.test(String.fromCodePoint(code));

/** Persian, Hindi and emoji need joiners. Anywhere else they do nothing. */
function shapesItsNeighbours(points: number[], index: number): boolean {
  if (index === 0) return false;
  let before = points[index - 1];
  if (isSelector(points[index])) return isSymbol(before);
  if (index + 1 >= points.length) return false;
  const after = points[index + 1];
  if (isJoiningLetter(before) && isJoiningLetter(after)) return true;
  if (isSelector(before)) {
    if (index < 2) return false;
    before = points[index - 2];
  }
  return points[index] === JOINER && isSymbol(before) && isSymbol(after);
}

/**
 * The text with every hidden or reversing character written out: U+202E
 * becomes `\u{202E}`. Line feeds, tabs and the joiners that Persian, Hindi and
 * emoji are spelled with stay.
 */
export function visibleText(value: string): string {
  // Stored calls are not always what their type says, and a page that fails to
  // draw a held call would be worse than the character.
  const text = String(value ?? '');
  if (/^[\t\n\x20-\x7e]*$/.test(text)) return text;
  const points = Array.from(text.replace(/\r\n/g, '\n'), (char) =>
    char.codePointAt(0)!
  );
  return points
    .map((code, index) =>
      isHidden(code) ||
      ((code === 0x200c || code === JOINER || isSelector(code)) &&
        !shapesItsNeighbours(points, index))
        ? `\\u{${code.toString(16).toUpperCase()}}`
        : String.fromCodePoint(code)
    )
    .join('');
}

/** The same on one line: a line break or a tab becomes a space. */
export function visibleLine(text: string): string {
  return visibleText(text).replace(/[\n\t]+/g, ' ');
}
