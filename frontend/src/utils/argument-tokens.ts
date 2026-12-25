import { createLowlight } from 'lowlight';
import javascript from 'highlight.js/lib/languages/javascript';
import typescript from 'highlight.js/lib/languages/typescript';
import sql from 'highlight.js/lib/languages/sql';
import json from 'highlight.js/lib/languages/json';
import bash from 'highlight.js/lib/languages/bash';
import yaml from 'highlight.js/lib/languages/yaml';
import jsTokens from 'js-tokens';
import { unraw } from 'unraw';
import type { RootContent } from 'hast';
import type { Language } from './argument-language';

const highlighter = createLowlight({
  javascript,
  typescript,
  sql,
  json,
  bash,
  yaml,
});
const foldAt = 512;
export type Piece = { text: string; tone?: string; file?: string };
export type Reading = { lines: Piece[][]; formatted: boolean; folded: boolean };

/** Keep only text and syntax categories. No HTML from the lexer reaches Lit. */
function* flatten(nodes: RootContent[], tone?: string): Generator<Piece> {
  for (const node of nodes) {
    if (node.type === 'text') yield { text: node.value, tone };
    if (node.type === 'element') {
      const classes = node.properties.className;
      yield* flatten(
        node.children,
        Array.isArray(classes) ? String(classes[0]) : tone
      );
    }
  }
}

function* parts(
  source: string,
  language: Language,
  raw: boolean
): Generator<Piece> {
  if (
    !raw &&
    source.length >= foldAt &&
    ['javascript', 'typescript', 'json'].includes(language)
  ) {
    let cursor = 0,
      offset = 0;
    for (const token of jsTokens(source)) {
      const start = offset;
      offset += token.value.length;
      if (
        (token.type !== 'StringLiteral' &&
          token.type !== 'NoSubstitutionTemplate') ||
        !token.closed ||
        token.value.length <= foldAt
      )
        continue;
      let file: string;
      try {
        file =
          language === 'json'
            ? JSON.parse(token.value)
            : unraw(token.value.slice(1, -1));
      } catch {
        continue;
      }
      yield* parts(source.slice(cursor, start), language, true);
      yield { text: token.value, file };
      cursor = offset;
    }
    source = source.slice(cursor);
  }
  if (language === 'text' || source.length > 200000) {
    yield { text: source };
    return;
  }
  yield* flatten(highlighter.highlight(language, source).children);
}

/** Insert visual breaks only at clause tokens, never by rewriting the input. */
export function readArgument(
  source: string,
  language: Language,
  raw: boolean
): Reading {
  const lines: Piece[][] = [[]];
  let formatted = false,
    folded = false;
  const formatSql =
    !raw &&
    language === 'sql' &&
    source.length > 240 &&
    !/\$\w*\$/.test(source);
  for (const piece of parts(source, language, raw)) {
    if (piece.file !== undefined) {
      lines[lines.length - 1].push(piece);
      folded = true;
      continue;
    }
    if (
      formatSql &&
      piece.tone === 'hljs-keyword' &&
      /^(?:FROM|WHERE|JOIN|GROUP|ORDER|HAVING|UNION|LIMIT|VALUES|SET|RETURNING|AND|OR)$/i.test(
        piece.text
      ) &&
      lines[lines.length - 1].length
    ) {
      lines.push([]);
      formatted = true;
    }
    const breaks = formatSql && !piece.tone ? /(\n|,[ \t]+)/ : /(\n)/;
    for (const text of piece.text.split(breaks)) {
      if (!text) continue;
      if (text === '\n') {
        lines.push([]);
      } else if (formatSql && !piece.tone && /^,[ \t]+$/.test(text)) {
        lines[lines.length - 1].push({ text: ',' });
        lines.push([]);
        formatted = true;
      } else {
        lines[lines.length - 1].push({ text, tone: piece.tone });
      }
    }
  }
  return { lines, formatted, folded };
}
