import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import {
  pageId,
  pageUrl,
  readNav,
  readPage,
  readText,
  renderIndex,
  renderServerIndex,
} from './build-docs-index.mjs';

test('the docs index parser is pinned as a direct dev dependency', () => {
  const require = createRequire(import.meta.url);
  const { devDependencies } = require('../package.json');
  assert.equal(devDependencies.parse5, require('parse5/package.json').version);
});

// Frontend-only checkouts and build contexts carry no docs sources; the
// freshness check runs wherever the docs and mkdocs.yml are present.
const docsSources = existsSync(new URL('../../mkdocs.yml', import.meta.url));

test(
  'the committed docs index matches the published docs',
  { skip: !docsSources && 'docs sources absent' },
  async () => {
    const committed = readFileSync(
      new URL('../src/generated/docs-index.ts', import.meta.url),
      'utf8'
    );
    assert.equal(
      committed,
      await renderIndex(),
      'run node scripts/build-docs-index.mjs'
    );
  }
);

test(
  'the committed server index matches the published docs',
  { skip: !docsSources && 'docs sources absent' },
  () => {
    const committed = readFileSync(
      new URL('../../backend/preloop/catalog/docs_index.json', import.meta.url),
      'utf8'
    );
    assert.equal(
      committed,
      renderServerIndex(),
      'run node scripts/build-docs-index.mjs'
    );
  }
);

test('the server text keeps prose and lists and drops code', () => {
  assert.equal(
    readText(
      '# Title\n\nEditions: all.\n\n- One [link](x.md)\n\n```\nsecret = 1\n```\n\n| A | B |\n| --- | --- |\n| c | d |\n'
    ),
    'Title One link A B c d'
  );
  assert.equal(
    pageId('https://docs.preloop.ai/guide/flows/x/'),
    'guide/flows/x'
  );
  assert.equal(pageId('https://docs.preloop.ai/'), 'index');
});

test('nav entries keep their section and quoted titles', () => {
  const nav = readNav(
    'nav:\n  - Flows:\n      - Presets:\n          - "Pull request review": guide/flows/pull-request-review.md\nother: 1\n'
  );
  assert.deepEqual(nav, [
    {
      title: 'Pull request review',
      path: 'guide/flows/pull-request-review.md',
      section: 'Flows',
    },
  ]);
});

test('pages map to public signed-out addresses', () => {
  assert.equal(
    pageUrl('guide/flows/pull-request-review.md'),
    'https://docs.preloop.ai/guide/flows/pull-request-review/'
  );
  assert.equal(
    pageUrl('guide/providers/index.md'),
    'https://docs.preloop.ai/guide/providers/'
  );
  assert.equal(pageUrl('index.md'), 'https://docs.preloop.ai/');
});

test('excerpts skip editions lines, code and markup', () => {
  const page = readPage(
    '# Title\n\nEditions: all.\n\n```\nsecret = 1\n```\n\nReviews a [pull request](x.md) for `quality`.\n\n## Set up {#setup}\n'
  );
  assert.equal(page.excerpt, 'Reviews a pull request for quality.');
  assert.deepEqual(page.headings, ['Set up']);
});

test('nested markup keeps the visible heading and excerpt text', () => {
  const page = readPage(
    '## <span title="a > b">Set <em>up</em></span> **reviews** {#setup}\n\n' +
      'Read <a href="other.md"><strong>tips</strong> &amp; examples</a>.<br>Try `review`.'
  );
  assert.deepEqual(page.headings, ['Set up reviews']);
  assert.equal(page.excerpt, 'Read tips & examples. Try review.');
});

test('comments and non-content elements never supply search text', () => {
  const page = readPage(
    '## Review <!-- a > b --> changes\n\n' +
      '<style>.hidden { color: red }</style><script>ignore()</script>\n\n' +
      'Keep <template>hidden</template>the explanation.'
  );
  assert.deepEqual(page.headings, ['Review changes']);
  assert.equal(page.excerpt, 'Keep the explanation.');
});

test('incomplete tags stop at the current heading or paragraph', () => {
  const page = readPage(
    '## Review <span title="unfinished\n\n' +
      'Read the guide. <script\n\n' +
      '### Next <strong>steps'
  );
  assert.deepEqual(page.headings, ['Review', 'Next steps']);
  assert.equal(page.excerpt, 'Read the guide.');
});

test('broken markup cannot join fragments into a script tag', () => {
  const { excerpt } = readPage(
    'Use <<b>script</b> or <scr<script>ipt> safely.'
  );
  assert.doesNotMatch(excerpt, /<script/iu);
  assert.match(excerpt, /^Use .* safely\.$/u);
});

test('empty markup leaves room for meaningful headings and comparisons', () => {
  const { headings } = readPage(
    '## <span></span>\n'.repeat(24) + '### Limits when 1 < 2 and 3 > 2'
  );
  assert.deepEqual(headings, ['Limits when 1 < 2 and 3 > 2']);
});
