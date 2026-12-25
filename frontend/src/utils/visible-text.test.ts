import { expect } from '@open-wc/testing';
import { visibleLine, visibleText } from './visible-text';

/** The cases of `backend/tests/utils/test_visible_text.py`. */
describe('visible text', () => {
  it('writes out a hidden or reversing character', () => {
    for (const code of [
      0x00, 0x08, 0x0b, 0x0d, 0x1b, 0x1f, 0x7f, 0x9f, 0xad, 0x34f, 0x61c,
      0x115f, 0x1160, 0x17b4, 0x17b5, 0x180b, 0x180e, 0x180f, 0x200b, 0x200e,
      0x200f, 0x2028, 0x2029, 0x202a, 0x202e, 0x2060, 0x2066, 0x2069, 0x206a,
      0x206f, 0x2800, 0x3164, 0xfeff, 0xffa0, 0xfff0, 0xfffb, 0xd800, 0xdfff,
      0x1bca0, 0x1bca3, 0x1d173, 0x1d17a, 0xe0000, 0xe0041, 0xe0fff,
      // Joiners and variation selectors with nothing to shape.
      0x200c, 0x200d, 0xfe00, 0xfe0f,
    ]) {
      const hex = code.toString(16).toUpperCase();
      expect(visibleText(`a${String.fromCodePoint(code)}b`)).to.equal(
        `a\\u{${hex}}b`
      );
    }
  });

  it('leaves ordinary text as it is', () => {
    for (const text of [
      '',
      'rm -rf /tmp/x\n\tdone',
      'caf\u00e9 \u4f60\u597d',
      // A Persian word and a Hindi conjunct that need their joiner.
      '\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645',
      '\u0915\u094d\u200d\u0937',
      // Emoji: presentation selector, family, heart on fire, skin tone.
      '\u26a0\ufe0f',
      '\u{1f468}\u200d\u{1f469}\u200d\u{1f467}',
      '\u2764\ufe0f\u200d\u{1f525}',
      '\u{1f469}\u{1f3fd}\u200d\u{1f4bb}',
      '10\u00a0000\u202f\u20ac',
    ])
      expect(visibleText(text)).to.equal(text);
  });

  it('changes nothing the second time', () => {
    const once = visibleText('a\u202eb\u200d');
    expect(visibleText(once)).to.equal(once);
  });

  it('reads line ends as line ends, or as one space on one line', () => {
    expect(visibleText('a\r\nb\u200b')).to.equal('a\nb\\u{200B}');
    expect(visibleLine('a\r\n\tb\u200b')).to.equal('a b\\u{200B}');
  });
});
