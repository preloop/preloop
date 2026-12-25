#!/usr/bin/env node
// Builds the local help index that Find searches. It reads only the pages
// that the public documentation site publishes (the mkdocs nav), skips the
// contributor sections, and keeps the title, section, headings and a short
// plain-text excerpt per page. It also writes the server's copy, with fuller
// text, which the Preloop agent searches without any network call. Run
// `node scripts/build-docs-index.mjs` after changing docs; `--check` fails
// when either committed index is out of date.
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseFragment } from 'parse5';
import * as prettier from 'prettier';

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, '..', '..');
const out = join(here, '..', 'src', 'generated', 'docs-index.ts');
const serverOut = join(
  root,
  'backend',
  'preloop',
  'catalog',
  'docs_index.json'
);
const SITE = 'https://docs.preloop.ai/';
/** Sections written for contributors, not for people using the console. */
const SKIPPED_SECTIONS = new Set([
  'Contributing',
  'Architecture (for contributors)',
]);
const SKIPPED_PATHS = [/^pricing\/reviews\//u];
const EXCERPT_CHARS = 220;
/** Enough of a page to judge what it covers, and small enough to ship. */
const TEXT_CHARS = 1600;

/** Nav entries in order: [{ title, path, section }]. */
export function readNav(yaml) {
  const lines = yaml.split('\n');
  const start = lines.findIndex((line) => line === 'nav:');
  const entries = [];
  let section = '';
  for (const line of lines.slice(start + 1)) {
    if (/^\S/u.test(line)) break;
    const top = /^ {2}- "?([^":]+(?::[^":]+)?)"?:\s*$/u.exec(line);
    if (top) {
      section = top[1].trim();
      continue;
    }
    const leaf = /^\s+- ['"]?(.+?)['"]?:\s+(\S+\.md)\s*$/u.exec(line);
    if (leaf) entries.push({ title: leaf[1], path: leaf[2], section });
  }
  return entries;
}

/** Public, signed-out address of a page (mkdocs directory URLs). */
export function pageUrl(path) {
  const page = path
    .replace(/(^|\/)(index|README)\.md$/u, '$1')
    .replace(/\.md$/u, '/');
  return SITE + page;
}

/**
 * Collect prose from a parsed fragment for Find's Lit text bindings.
 *
 * @param {import('parse5').Node} node
 * @returns {string}
 */
function visibleText(node) {
  if (!('childNodes' in node))
    return node.nodeName === '#text' ? node.value : '';
  if (['script', 'style', 'template', 'br'].includes(node.nodeName)) return ' ';
  return node.childNodes.map(visibleText).join('');
}

/**
 * @param {string} text Heading or paragraph from the Markdown source.
 * @returns {string} Plain text for the local search index.
 */
function plain(text) {
  return (
    visibleText(parseFragment(text))
      .replace(/!\[[^\]]*\]\([^)]*\)/gu, '')
      .replace(/\[([^\]]+)\]\([^)]*\)/gu, '$1')
      .replace(/[`*_]+/gu, '')
      .replace(/\{[#.][^}]*\}/gu, '')
      // Keep literal comparisons while separating a stray '<' from the next word.
      .replaceAll('<', ' < ')
      .replace(/\s+/gu, ' ')
      .trim()
  );
}

function clip(text) {
  if (text.length <= EXCERPT_CHARS) return text;
  const cut = text.slice(0, EXCERPT_CHARS);
  return `${cut.slice(0, cut.lastIndexOf(' '))}…`;
}

/** Headings and the first explanatory paragraph of a markdown page. */
export function readPage(markdown) {
  const body = markdown.replace(/^---\n[\s\S]*?\n---\n/u, '');
  const headings = [];
  const paragraphs = [];
  let fence = false;
  let block = [];
  const flush = () => {
    if (!block.length) return;
    const text = plain(block.join(' '));
    block = [];
    if (text && !/^Editions:/u.test(text)) paragraphs.push(text);
  };
  for (const line of body.split('\n')) {
    if (/^\s*(```|~~~)/u.test(line)) {
      fence = !fence;
      flush();
      continue;
    }
    if (fence) continue;
    const heading = /^#{2,3}\s+(.+)$/u.exec(line);
    if (heading) {
      flush();
      const title = plain(heading[1]);
      if (title) headings.push(title);
    } else if (/^\s*$/u.test(line) || /^\s*([|>!-]|\d+\.|#)/u.test(line)) {
      flush();
    } else block.push(line);
  }
  flush();
  return {
    headings: headings.slice(0, 24),
    excerpt: clip(paragraphs[0] ?? ''),
  };
}

/** The prose of a page in reading order: headings, paragraphs and lists. */
export function readText(markdown) {
  const kept = [];
  let fence = false;
  for (const line of markdown
    .replace(/^---\n[\s\S]*?\n---\n/u, '')
    .split('\n')) {
    if (/^\s*(```|~~~)/u.test(line)) fence = !fence;
    else if (!fence && !/^\s*(\|?[\s|:-]+\|?|!!!.*|Editions:.*)$/u.test(line))
      kept.push(
        line
          .replace(/^\s*(#+|[-*+]|\d+\.|>)\s+/u, '')
          .replace(/\s*\|\s*/gu, ' ')
      );
  }
  const text = plain(kept.join('\n'));
  return text.length <= TEXT_CHARS
    ? text
    : text.slice(0, text.lastIndexOf(' ', TEXT_CHARS));
}

/** A stable id: the page's path on the documentation site. */
export function pageId(url) {
  return url.slice(SITE.length).replace(/\/$/u, '') || 'index';
}

function pages(read) {
  const nav = readNav(readFileSync(join(root, 'mkdocs.yml'), 'utf8'));
  const seen = new Set();
  const found = [];
  for (const { title, path, section } of nav) {
    if (SKIPPED_SECTIONS.has(section) || seen.has(path)) continue;
    if (SKIPPED_PATHS.some((pattern) => pattern.test(path))) continue;
    seen.add(path);
    found.push({
      title,
      section,
      url: pageUrl(path),
      ...read(readFileSync(join(root, 'docs', path), 'utf8')),
    });
  }
  return found;
}

export function buildIndex() {
  return pages(readPage);
}

/** The server's copy: one page per line, so a change shows as one line. */
export function renderServerIndex() {
  const rows = pages((markdown) => ({
    headings: readPage(markdown).headings,
    text: readText(markdown),
  })).map(({ url, title, section, headings, text }) =>
    JSON.stringify({ id: pageId(url), title, section, headings, text })
  );
  return `[\n${rows.join(',\n')}\n]\n`;
}

/** The index as a typed module, formatted like the rest of src/. */
export async function renderIndex() {
  const source =
    '// Generated by scripts/build-docs-index.mjs from mkdocs.yml and docs/.\n' +
    '// Do not edit by hand: run `node scripts/build-docs-index.mjs`.\n' +
    "import type { DocsPage } from '../console-docs-search';\n\n" +
    `export const DOCS_PAGES: readonly DocsPage[] = ${JSON.stringify(buildIndex())};\n`;
  const options = (await prettier.resolveConfig(out)) ?? {};
  return prettier.format(source, { ...options, filepath: out });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  for (const [file, text] of [
    [out, await renderIndex()],
    [serverOut, renderServerIndex()],
  ]) {
    if (process.argv.includes('--check')) {
      if (readFileSync(file, 'utf8') !== text) {
        console.error(
          `${file} is stale: run node scripts/build-docs-index.mjs`
        );
        process.exit(1);
      }
    } else writeFileSync(file, text);
  }
}
