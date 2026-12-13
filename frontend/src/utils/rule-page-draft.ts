import type { RuleAction } from '../api';
import {
  describeCondition,
  type SchemaPath,
  type RuleHint,
  type RuleAmount,
} from './rule-words';

export type ArgumentCondition = {
  field: string;
  operator: string;
  value: string;
  type: string;
};
export const operatorWords: Record<string, string> = {
  empty: 'is empty',
  '==': 'is',
  '!=': 'is not',
  '>': 'is over',
  '>=': 'is at least',
  '<': 'is under',
  '<=': 'is at most',
  startsWith: 'starts with',
  contains: 'contains',
  endsWith: 'ends with',
  in: 'is one of',
};

export function operatorsFor(type: string): string[] {
  if (['integer', 'number'].includes(type))
    return ['==', '!=', '>', '>=', '<', '<='];
  if (type === 'string')
    return ['==', '!=', 'startsWith', 'contains', 'endsWith', 'in', 'empty'];
  return ['==', '!='];
}

export function shortValue(value: string, limit = 52): string {
  return value.length > limit ? value.slice(0, limit - 1) + '…' : value;
}

export function conditionWords(condition: ArgumentCondition): string {
  if (condition.operator === 'empty') return condition.field + ' is empty';
  const part = describeCondition({
    ...condition,
    operator:
      { startsWith: 'starts_with', endsWith: 'ends_with' }[
        condition.operator
      ] || condition.operator,
    value: shortValue(condition.value),
  });
  return part.replace(/^when /, '') || 'an unfinished condition';
}

/** Keep the tool's JSON types, including strings that happen to look numeric. */
export function expressionFor(c: ArgumentCondition): string {
  if (!c.field) throw new Error('Choose an argument.');
  // JSON escapes require the CEL string parser. Bracket access selects CEL
  // for these comparisons while ordinary numeric comparisons keep their normal semantics.
  const escaped = c.type === 'string' && JSON.stringify(c.value).includes('\\');
  const field = c.field
    .split('.')
    .reduce(
      (path, key) =>
        /^[A-Za-z_]\w*$/.test(key) && !escaped
          ? path + '.' + key
          : path + '[' + JSON.stringify(key) + ']',
      'args'
    );
  if (c.operator === 'empty' && c.type === 'string') return field + ' == ""';
  if (!c.value) throw new Error('Enter a value for ' + c.field + '.');
  let value: unknown = c.value;
  if (c.operator === 'in') {
    const values = c.value
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (!values.length) throw new Error('Enter at least one value.');
    return field + ' in ' + JSON.stringify(values);
  }
  if (c.type !== 'string') {
    try {
      value = JSON.parse(c.value);
    } catch {
      throw new Error('Enter a valid ' + c.type + ' for ' + c.field + '.');
    }
    const kind =
      value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
    if (
      kind !== (c.type === 'integer' ? 'number' : c.type) ||
      (c.type === 'integer' && !Number.isInteger(value)) ||
      (kind === 'number' && !Number.isFinite(value))
    )
      throw new Error('Enter a valid ' + c.type + ' for ' + c.field + '.');
  }
  if (!operatorsFor(c.type).includes(c.operator))
    throw new Error('Choose a supported operator.');
  const literal = JSON.stringify(value);
  return ['startsWith', 'contains', 'endsWith'].includes(c.operator)
    ? field + '.' + c.operator + '(' + literal + ')'
    : field + ' ' + c.operator + ' ' + literal;
}

/** Only import expressions the builder can edit without changing their meaning. */
export function parseConditions(
  expression: string,
  paths: SchemaPath[]
): { rows: ArgumentCondition[]; join: 'AND' | 'OR' } | null {
  const parts: string[] = [];
  let start = 0;
  let join: 'AND' | 'OR' | undefined;
  // Skip whole string literals so operators in user data remain literal text.
  for (const token of expression.matchAll(/"(?:[^"\\]|\\.)*"|&&|\|\|/g)) {
    if (token[0].startsWith('"')) continue;
    const operator = token[0] === '&&' ? 'AND' : 'OR';
    if (join && operator !== join) return null;
    join = operator;
    parts.push(expression.slice(start, token.index));
    start = token.index! + 2;
  }
  parts.push(expression.slice(start));
  const rows: ArgumentCondition[] = [];
  for (const part of parts) {
    const comparison =
      /^args((?:\.[A-Za-z_]\w*|\["(?:[^"\\]|\\.)*"\])+?)\s*(?:(==|!=|>=|<=|>|<|\bin\b)\s*(.+)|\.(startsWith|contains|endsWith)\((.+)\))$/s.exec(
        part.trim()
      );
    if (!comparison) return null;
    let keys: string[];
    let literal: unknown;
    try {
      keys = Array.from(
        comparison[1].matchAll(/\.([A-Za-z_]\w*)|\[("(?:[^"\\]|\\.)*")\]/g),
        (k) => k[1] || JSON.parse(k[2])
      );
      literal = JSON.parse(comparison[3] || comparison[5]);
    } catch {
      return null;
    }
    if (keys.some((key) => !key || key.includes('.'))) return null;
    const field = keys.join('.');
    const operator = comparison[2] || comparison[4];
    const schemaType = paths.find((p) => p.path === field)?.type;
    let type =
      literal === null
        ? 'null'
        : Array.isArray(literal)
          ? 'array'
          : typeof literal;
    let value = typeof literal === 'string' ? literal : JSON.stringify(literal);
    if (type === 'number' && schemaType === 'integer') type = 'integer';
    if (operator === 'in') {
      if (
        !Array.isArray(literal) ||
        literal.length === 0 ||
        literal.some(
          (v) =>
            typeof v !== 'string' ||
            !v.trim() ||
            v.trim() !== v ||
            v.includes(',')
        )
      )
        return null;
      type = 'string';
      value = literal.join(', ');
    }
    if (
      !operatorsFor(type).includes(operator) ||
      (value === '' && operator !== '==')
    )
      return null;
    rows.push({
      field,
      type,
      operator: value === '' ? 'empty' : operator,
      value,
    });
  }
  return { rows, join: join || 'AND' };
}

/** Recognise simple money thresholds only when both the intent and units are known. */
export function draftThreshold(
  prompt: string,
  tool: string,
  paths: SchemaPath[],
  hints: RuleHint[],
  amounts: RuleAmount[]
): { rows: ArgumentCondition[]; action: RuleAction } | null {
  const match =
    /^([\w ]+?)\s+(over|under|at least|at most)\s+(?:\$\s*)?(\d+(?:\.\d{1,2})?)\s*(?:dollars?|usd)?\s+(need(?:s)? approval|require(?:s)? approval|are allowed|are denied)[.!]?$/i.exec(
      prompt.trim()
    );
  if (!match) return null;
  const subject = match[1].trim().toLowerCase().replace(/s$/, '');
  const concernsTool = tool
    .toLowerCase()
    .split(/[^a-z]+/)
    .some((s) => s.replace(/s$/, '') === subject);
  const hint = hints.find(
    (h) =>
      h.tool === tool &&
      (h.intent.toLowerCase() === subject ||
        h.label.replace(/^(a|an) /, '').toLowerCase() === subject)
  );
  if (!concernsTool && !hint) return null;
  const candidates = paths.filter(
    (p) =>
      ['number', 'integer'].includes(p.type || '') &&
      (amounts.some((a) => a.tool === tool && a.argument === p.path) ||
        /\b(?:USD|dollars?)\b/i.test(p.description || ''))
  );
  if (candidates.length !== 1) return null;
  const field = candidates[0];
  const amount = Number(match[3]);
  if (!Number.isSafeInteger(Math.round(amount * 100))) return null;
  const unit = amounts.find(
    (a) => a.tool === tool && a.argument === field.path
  );
  // A currency-specific instruction cannot safely constrain a multi-currency field.
  if (!/\b(?:USD|US dollars?)\b/i.test(field.description || '')) return null;
  if (!unit && /\b(?:cents?|minor|smallest)\b/i.test(field.description || ''))
    return null;
  const operator = { over: '>', under: '<', 'at least': '>=', 'at most': '<=' }[
    match[2].toLowerCase()
  ]!;
  const rows: ArgumentCondition[] = [];
  if (!concernsTool && hint) {
    const parsed = parseConditions(hint.condition, paths);
    if (!parsed || parsed.join !== 'AND') return null;
    rows.push(...parsed.rows);
  }
  const value = (Math.round(amount * 100) * (unit?.minor_units || 1)) / 100;
  if (field.type === 'integer' && !Number.isSafeInteger(value)) return null;
  rows.push({
    field: field.path,
    type: field.type!,
    operator,
    value: String(value),
  });
  const decision = match[4].toLowerCase();
  return {
    rows,
    action:
      decision === 'are allowed'
        ? 'allow'
        : decision === 'are denied'
          ? 'deny'
          : 'require_approval',
  };
}

export function rulePageHref(
  source: string,
  tool: string,
  id = 'new',
  options: Record<string, string> = {}
): string {
  const query = new URLSearchParams({
    back: location.pathname + location.search,
    ...options,
  });
  return (
    '/console/tools/' +
    [source, tool, 'rules', id].map(encodeURIComponent).join('/') +
    '?' +
    query
  );
}

export function ruleReturnHref(query: URLSearchParams): string {
  const back = query.get('back');
  if (back?.startsWith('/console/')) {
    const url = new URL(back, location.origin);
    if (url.origin === location.origin && url.pathname.startsWith('/console/'))
      return url.pathname + url.search + url.hash;
  }
  return '/console/tools';
}
