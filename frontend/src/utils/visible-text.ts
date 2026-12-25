/**
 * Write out characters that hide text or turn it around.
 *
 * An agent chooses the text of its call. A character that is drawn as nothing,
 * or that reverses what follows, makes a command read as another one. The rules
 * are those of `backend/preloop/utils/visible_text.py`.
 */

const HIDDEN: readonly (readonly [number, number])[] = [
  // Controls, except tab and line feed.
  [0x00, 0x08],
  [0x0b, 0x1f],
  [0x7f, 0x9f],
  // Turn the text around, or break the line.
  [0x061c, 0x061c],
  [0x200e, 0x200f],
  [0x2028, 0x202e],
  [0x2066, 0x2069],
  // No width.
  [0x00ad, 0x00ad],
  [0x034f, 0x034f],
  [0x200b, 0x200b],
  [0x2060, 0x2065],
  [0x206a, 0x206f],
  [0xfeff, 0xfeff],
  [0xfff0, 0xfffb],
  // Letters and a pattern that are drawn as nothing.
  [0x115f, 0x1160],
  [0x17b4, 0x17b5],
  [0x180b, 0x180f],
  [0x2800, 0x2800],
  [0x3164, 0x3164],
  [0xffa0, 0xffa0],
  [0x1bca0, 0x1bca3],
  [0x1d173, 0x1d17a],
  // Tags and more variation selectors, which can carry a whole hidden text.
  [0xe0000, 0xe0fff],
  // Half of a pair.
  [0xd800, 0xdfff],
];

const JOINER = 0x200d;

const isHidden = (code: number): boolean =>
  HIDDEN.some(([first, last]) => first <= code && code <= last);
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
export function visibleText(text: string): string {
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
