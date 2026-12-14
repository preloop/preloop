import { describeCondition, type SchemaPath } from './rule-words';

export type ArgumentCondition = {
  field: string;
  operator: string;
  value: string;
  type: string;
  key?: string;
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
  matches: 'matches regex',
  glob: 'matches path pattern',
};

export function operatorsFor(type: string): string[] {
  if (['integer', 'number'].includes(type))
    return ['==', '!=', '>', '>=', '<', '<='];
  if (type === 'string')
    return [
      '==',
      '!=',
      'startsWith',
      'contains',
      'endsWith',
      'matches',
      'glob',
      'in',
      'empty',
    ];
  return ['==', '!='];
}

export function shortValue(value: string, limit = 52): string {
  return value.length > limit ? value.slice(0, limit - 1) + '…' : value;
}

export function conditionWords(condition: ArgumentCondition): string {
  if (condition.operator === 'empty') return condition.field + ' is empty';
  const part = describeCondition({
    ...condition,
    field: condition.key
      ? condition.field + '.' + condition.key
      : condition.field,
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
  const escaped =
    c.type === 'string' &&
    !['matches', 'glob'].includes(c.operator) &&
    JSON.stringify(c.value).includes('\\');
  const field =
    c.field
      .split('.')
      .reduce(
        (path, key) =>
          /^[A-Za-z_]\w*$/.test(key) && !escaped
            ? path + '.' + key
            : path + '[' + JSON.stringify(key) + ']',
        'args'
      ) + (c.key ? '[' + JSON.stringify(c.key) + ']' : '');
  if (c.key !== undefined && !c.key.trim())
    throw new Error('Enter a key for ' + c.field + '.');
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
  if (c.operator === 'glob' || c.operator === 'matches') {
    const pattern =
      c.operator === 'glob' ? globToAnchoredRegex(c.value) : c.value;
    try {
      new RegExp(pattern);
    } catch {
      throw new Error('That regex does not compile.');
    }
    return field + '.matches(' + JSON.stringify(pattern) + ')';
  }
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
      /^args((?:\.[A-Za-z_]\w*|\["(?:[^"\\]|\\.)*"\])+?)\s*(?:(==|!=|>=|<=|>|<|\bin\b)\s*(.+)|\.(startsWith|contains|endsWith|matches)\((.+)\))$/s.exec(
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

export function ruleReturnHref(query: URLSearchParams): string {
  const back = query.get('back');
  if (back?.startsWith('/console')) {
    const url = new URL(back, location.origin);
    if (
      url.origin === location.origin &&
      (url.pathname === '/console' || url.pathname.startsWith('/console/'))
    )
      return url.pathname + url.search + url.hash;
  }
  return '/console/tools';
}

/**
 * Translate a glob path pattern to an anchored regex.
 *
 * A double-star followed by a slash becomes a non-capturing optional
 * prefix that matches zero or more directories. A trailing double-star
 * becomes ".*". A single star becomes "[^/]*". A question mark becomes
 * "[^/]". Other regex metacharacters are escaped. The result is wrapped
 * with "(^|/)" and "$" so ".github/**" matches a path segment, not a
 * substring.
 */
export function globToAnchoredRegex(glob: string): string {
  let out = '';
  let i = 0;
  while (i < glob.length) {
    if (glob.startsWith('**', i)) {
      if (glob[i + 2] === '/') {
        out += '(?:.*/)?';
        i += 3;
      } else {
        out += '.*';
        i += 2;
      }
      continue;
    }
    const ch = glob[i];
    if (ch === '*') {
      out += '[^/]*';
    } else if (ch === '?') {
      out += '[^/]';
    } else if (/[.+^${}()|[\]\\]/.test(ch)) {
      out += '\\' + ch;
    } else {
      out += ch;
    }
    i += 1;
  }
  return `(^|/)${out}$`;
}
