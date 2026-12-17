import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { pageUrl, readNav, readPage, renderIndex } from './build-docs-index.mjs';

// Frontend-only checkouts and build contexts carry no docs sources; the
// freshness check runs wherever the docs and mkdocs.yml are present.
const docsSources = existsSync(new URL('../../mkdocs.yml', import.meta.url));

test('the committed docs index matches the published docs', { skip: !docsSources && 'docs sources absent' }, async () => {
  const committed = readFileSync(
    new URL('../src/generated/docs-index.ts', import.meta.url),
    'utf8'
  );
  assert.equal(committed, await renderIndex(), 'run node scripts/build-docs-index.mjs');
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
  assert.equal(pageUrl('guide/flows/pull-request-review.md'), 'https://docs.preloop.ai/guide/flows/pull-request-review/');
  assert.equal(pageUrl('guide/providers/index.md'), 'https://docs.preloop.ai/guide/providers/');
  assert.equal(pageUrl('index.md'), 'https://docs.preloop.ai/');
});

test('excerpts skip editions lines, code and markup', () => {
  const page = readPage(
    '# Title\n\nEditions: all.\n\n```\nsecret = 1\n```\n\nReviews a [pull request](x.md) for `quality`.\n\n## Set up {#setup}\n'
  );
  assert.equal(page.excerpt, 'Reviews a pull request for quality.');
  assert.deepEqual(page.headings, ['Set up']);
});
