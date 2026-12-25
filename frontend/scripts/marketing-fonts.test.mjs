// Every font file a stylesheet names must exist in public/ and be a real
// woff2. The landing page named 'Inter' for months with no file behind it,
// so visitors saw their system sans; a browser test cannot catch that,
// because the test server does not serve public/.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const sheets = [
  'src/styles/marketing-fonts.css',
  'src/styles/console-fonts.css',
];

function fontUrls(sheet) {
  const css = readFileSync(join(root, sheet), 'utf8');
  return [...css.matchAll(/url\(['"]?([^'")]+)/g)].map((match) => match[1]);
}

for (const sheet of sheets) {
  test(`${sheet} names only woff2 files that ship in public/`, () => {
    const urls = fontUrls(sheet);
    assert.ok(urls.length > 0, 'the sheet declares at least one font file');
    for (const url of urls) {
      assert.match(url, /^\/fonts\/[\w-]+\/[\w-]+\.woff2$/, url);
      const bytes = readFileSync(join(root, 'public', url));
      assert.equal(bytes.subarray(0, 4).toString('latin1'), 'wOF2', url);
    }
  });
}

test('every font folder carries its licence text', () => {
  for (const sheet of sheets) {
    for (const url of fontUrls(sheet)) {
      const licence = join(root, 'public', dirname(url), 'OFL.txt');
      assert.match(readFileSync(licence, 'utf8'), /SIL Open Font License/);
    }
  }
});

test('the landing page names the face through the shared token', () => {
  const landing = readFileSync(join(root, 'src/styles/landing.css'), 'utf8');
  assert.doesNotMatch(
    landing,
    /font-family:\s*'Inter',\s*sans-serif/,
    "use var(--marketing-font-sans) so the fallback stack is the same everywhere"
  );
});
