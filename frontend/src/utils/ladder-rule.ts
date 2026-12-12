import type { RuleAction } from '../api';
import type { SchemaPath } from './rule-words';

export const decisions: Record<RuleAction, string> = {
  allow: 'Allow',
  require_approval: 'Ask for approval',
  deny: 'Deny',
};

export const operators: Record<string, string> = {
  '==': 'is',
  '!=': 'is not',
  '>': 'is over',
  '>=': 'is at least',
  '<': 'is under',
  '<=': 'is at most',
  contains: 'contains',
  startsWith: 'starts with',
};

export interface Term {
  field: string;
  operator: string;
  value: string;
  type: string;
}

export interface LadderDraft {
  action: RuleAction;
  workflow: string;
  terms: Term[];
  expression?: string;
  description: string | null;
  enabled: boolean;
}

export interface ApprovalStart {
  toolKey: string;
  arguments: Record<string, unknown>;
  workflow: string;
  beforeId?: string;
  beforeAction?: RuleAction;
}

export function shownValue(value: string, limit = 48): string {
  return value.length > limit ? value.slice(0, limit - 1) + '…' : value;
}

function argumentPath(field: string): string {
  return field
    .split('.')
    .reduce(
      (path, key) =>
        /^[A-Za-z_]\w*$/.test(key)
          ? path + '.' + key
          : path + '[' + JSON.stringify(key) + ']',
      'args'
    );
}

function literal(term: Term): string {
  if (term.type === 'number' || term.type === 'integer') {
    const n = Number(term.value);
    if (
      !term.value.trim() ||
      !Number.isFinite(n) ||
      (term.type === 'integer' && !Number.isSafeInteger(n))
    )
      throw new Error(
        'Enter a finite ' +
          (term.type === 'integer' ? 'whole number.' : 'number.')
      );
    return String(n);
  }
  if (
    term.type === 'boolean' ||
    term.type === 'object' ||
    term.type === 'array' ||
    term.type === 'null'
  ) {
    let v: unknown;
    try {
      v = JSON.parse(term.value);
    } catch {
      throw new Error('Enter a valid JSON value.');
    }
    const type = v === null ? 'null' : Array.isArray(v) ? 'array' : typeof v;
    if (type !== term.type)
      throw new Error('Enter a value of type ' + term.type + '.');
    return JSON.stringify(v);
  }
  return JSON.stringify(term.value);
}

export function draftExpression(draft: LadderDraft): string | null {
  if (draft.expression !== undefined) return draft.expression || null;
  return (
    draft.terms
      .map((term) => {
        const path = argumentPath(term.field);
        const value = literal(term);
        return term.operator === 'contains' || term.operator === 'startsWith'
          ? path + '.' + term.operator + '(' + value + ')'
          : path + ' ' + term.operator + ' ' + value;
      })
      .join(' && ') || null
  );
}

export function readCondition(expression: string | null): Term | null {
  const match = expression?.match(
    /^args\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*(==|!=|>=|<=|>|<)\s*(.+)$/s
  );
  if (!match) return null;
  try {
    const value = JSON.parse(match[3]);
    const type =
      value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
    return {
      field: match[1],
      operator: match[2],
      type,
      value:
        type === 'number'
          ? match[3].trim()
          : type === 'string'
            ? value
            : JSON.stringify(value),
    };
  } catch {
    return null;
  }
}

/** Split top-level conjunctions without splitting a quoted argument value. */
function clauses(expression: string): string[] {
  const parts: string[] = [];
  let depth = 0,
    quote = '',
    escaped = false,
    start = 0;
  for (let i = 0; i < expression.length; i++) {
    const ch = expression[i];
    if (quote) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === quote) quote = '';
    } else if (ch === '"' || ch === "'") quote = ch;
    else if ('([{'.includes(ch)) depth++;
    else if (')]}'.includes(ch)) depth--;
    else if (!depth && expression.startsWith('&&', i)) {
      parts.push(expression.slice(start, i).trim());
      start = ++i + 1;
    }
  }
  return [...parts, expression.slice(start).trim()];
}

/** Expose editable slots only when all clauses can round-trip through the builder. */
export function editableTerms(expression: string | null): Term[] {
  if (!expression) return [];
  const terms = clauses(expression).map(readCondition);
  return terms.every((term): term is Term => term !== null) ? terms : [];
}

function clauseWords(clause: string): string {
  const term = readCondition(clause);
  if (term)
    return (
      term.field + ' ' + operators[term.operator] + ' ' + shownValue(term.value)
    );
  const bracket = clause.match(
    /^args\[("(?:[^"\\]|\\.)*")\]\s*(==|!=)\s*(.+)$/s
  );
  if (bracket) {
    try {
      const value = JSON.parse(bracket[3]);
      return (
        JSON.parse(bracket[1]) +
        ' ' +
        operators[bracket[2]] +
        ' ' +
        shownValue(typeof value === 'string' ? value : JSON.stringify(value))
      );
    } catch {
      /* Preserve unrecognised expressions. */
    }
  }
  const method = clause.match(
    /^args\.([\w.]+)\.(contains|startsWith)\(("(?:[^"\\]|\\.)*")\)$/
  );
  if (method) {
    try {
      return (
        method[1] +
        ' ' +
        operators[method[2]] +
        ' ' +
        shownValue(JSON.parse(method[3]))
      );
    } catch {
      return shownValue(clause, 90);
    }
  }
  return shownValue(clause, 90);
}

export function conditionWords(expression: string | null): string {
  if (!expression || expression === 'true') return 'Every call';
  if (expression === 'code.writes')
    return 'If the code writes or cannot be inspected';
  if (expression === 'code.read_only') return 'If the code only reads';
  if (expression === 'code.requests.exists(r, r.method == "DELETE")')
    return 'If the code sends a DELETE request';
  return 'If ' + clauses(expression).map(clauseWords).join(' and ');
}

/** Keep original JSON keys intact, including keys with dots, quotes or spaces. */
export function callExpression(
  args: Record<string, unknown>,
  fields: string[]
): string | null {
  return (
    fields
      .map(
        (key) =>
          'args[' + JSON.stringify(key) + '] == ' + JSON.stringify(args[key])
      )
      .join(' && ') || null
  );
}

/** Recognise simple numeric instructions only when their field and units are known. */
export function spokenComparison(
  words: string,
  tool: string,
  paths: SchemaPath[]
): { term: Term; action: RuleAction } | null {
  const match = words
    .trim()
    .toLowerCase()
    .match(
      /^([\w .-]+?) (over|above|under|below|at least|at most) (\$?)(\d+(?:\.\d+)?)\s*(dollars?|cents?)? (need approval|needs approval|require approval|requires approval|are allowed|are denied)\.?$/
    );
  if (!match) return null;
  const subject = match[1];
  const sameTool =
    subject === tool.replace(/_/g, ' ') ||
    subject === tool.replace(/_/g, ' ') + 's';
  const field = paths.find((p) => p.path === (sameTool ? 'amount' : subject));
  if (!field || !['integer', 'number'].includes(field.type || '')) return null;
  let amount = Number(match[4]);
  if (match[3] || match[5]) {
    const desc = field.description?.toLowerCase() || '';
    const cents = /\bcents?\b/.test(desc);
    if (!cents && !/\b(?:dollars?|usd)\b/.test(desc)) return null;
    const inputCents = match[5]?.startsWith('cent');
    if (cents && !inputCents) amount = Math.round(amount * 100);
    if (!cents && inputCents) amount /= 100;
  }
  const op: Record<string, string> = {
    over: '>',
    above: '>',
    under: '<',
    below: '<',
    'at least': '>=',
    'at most': '<=',
  };
  return {
    term: {
      field: field.path,
      operator: op[match[2]],
      type: field.type!,
      value: String(amount),
    },
    action: match[6].endsWith('allowed')
      ? 'allow'
      : match[6].endsWith('denied')
        ? 'deny'
        : 'require_approval',
  };
}
