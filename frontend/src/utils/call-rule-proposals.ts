import type { RuleAction } from '../api';
import type { RuleAmount, RuleHint } from './rule-words';

export type Arguments = Record<string, unknown>;
export type Scalar = string | number | boolean;
export interface Proposal {
  words: string;
  expression: string | null;
  matchedCalls?: number;
}
export interface InputSchema {
  type?: string;
  description?: string;
  properties?: Record<string, InputSchema>;
  examples?: unknown[];
  default?: unknown;
  const?: unknown;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  items?: InputSchema;
}
export const everyCall: Proposal = { words: 'Every call', expression: null };
export const operatorWords = {
  '==': 'is',
  '!=': 'is not',
  '>': 'is over',
  '<': 'is under',
  '>=': 'is at least',
  '<=': 'is at most',
} as const;
export type Operator = keyof typeof operatorWords;

export function leaves(
  args: Arguments,
  prefix: string[] = []
): { path: string[]; value: Scalar }[] {
  return Object.entries(args).flatMap(([key, value]) => {
    const path = [...prefix, key];
    if (
      typeof value === 'string' ||
      typeof value === 'boolean' ||
      typeof value === 'number'
    )
      return [{ path, value }];
    if (
      value &&
      typeof value === 'object' &&
      !Array.isArray(value) &&
      path.length < 6
    )
      return leaves(value as Arguments, path);
    return [];
  });
}

export function preview(value: unknown, limit = 48): string {
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > limit ? text.slice(0, limit - 1) + '…' : text;
}

/** Stable argument identity, including nested maps whose keys arrived in a different order. */
export function argumentKey(args: Arguments): string {
  return JSON.stringify(args, (_key, value: unknown) =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(
          Object.entries(value).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        )
      : value
  );
}

export function comparison(
  path: string[],
  op: Operator,
  value: Scalar
): Proposal {
  let field = 'args';
  const checks: string[] = [];
  for (const part of path) {
    const key = JSON.stringify(part);
    if (field !== 'args') checks.push('type(' + field + ') == map');
    checks.push(key + ' in ' + field);
    field += '[' + key + ']';
  }
  if (typeof value === 'number')
    checks.push(
      '(type(' + field + ') == int || type(' + field + ') == double)'
    );
  else
    checks.push(
      'type(' +
        field +
        ') == ' +
        (typeof value === 'boolean' ? 'bool' : 'string')
    );
  checks.push(field + ' ' + op + ' ' + JSON.stringify(value));
  return {
    words: path.join('.') + ' ' + operatorWords[op] + ' ' + preview(value),
    expression: checks.join(' && '),
  };
}

/** Rank candidate predicates against both the checked and unchecked rows. */
export function inferProposals(
  calls: Arguments[],
  selected: Set<number>
): Proposal[] {
  if (!selected.size) return [];
  const flattened = calls.map(
    (args) =>
      new Map(
        leaves(args).map(({ path, value }) => [JSON.stringify(path), value])
      )
  );
  const candidates = new Map<
    string,
    { proposal: Proposal; hits: boolean[]; misses: number; threshold: boolean }
  >();
  function consider(
    proposal: Proposal,
    hits: boolean[],
    threshold = false
  ): void {
    if (!proposal.expression || candidates.has(proposal.expression)) return;
    if ([...selected].some((index) => !hits[index])) return;
    const misses = hits.filter(
      (hit, index) => hit && !selected.has(index)
    ).length;
    candidates.set(proposal.expression, {
      proposal: { ...proposal, matchedCalls: selected.size + misses },
      hits,
      misses,
      threshold,
    });
  }
  for (const [key] of flattened[[...selected][0]]) {
    const path: string[] = JSON.parse(key);
    const values = flattened.map((row) => row.get(key));
    const included = [...selected].map((index) => values[index]);
    const excluded = values.filter((_, index) => !selected.has(index));
    // A boundary observed on the other side is easier to explain than an arbitrary midpoint.
    for (const threshold of new Set(
      excluded.filter((v) => typeof v === 'number')
    )) {
      for (const op of ['>', '<'] as const) {
        consider(
          comparison(path, op, threshold),
          values.map(
            (v) =>
              typeof v === 'number' &&
              (op === '>' ? v > threshold : v < threshold)
          ),
          true
        );
      }
    }
    const value = included[0];
    if (value !== undefined && included.every((v) => v === value))
      consider(
        comparison(path, '==', value),
        values.map((v) => v === value)
      );
  }
  const ranked = [...candidates.values()].sort(
    (a, b) =>
      a.misses - b.misses ||
      Number(b.threshold) - Number(a.threshold) ||
      a.proposal.words.length - b.proposal.words.length
  );
  const choices = ranked.map((item) => item.proposal);
  if (!ranked.length || ranked[0].misses) {
    let pair: Proposal | undefined;
    // Candidates with the same coverage are interchangeable here. At most
    // five recent rows plus the approval can contribute distinct masks.
    const distinct = [
      ...new Map(
        [...ranked].reverse().map((c) => [c.hits.join(','), c])
      ).values(),
    ];
    for (const [index, first] of distinct.entries()) {
      const second = distinct
        .slice(index + 1)
        .find((other) =>
          first.hits.every(
            (hit, i) => !(hit && other.hits[i]) || selected.has(i)
          )
        );
      if (second) {
        pair = {
          words: first.proposal.words + ' and ' + second.proposal.words,
          expression:
            first.proposal.expression + ' && ' + second.proposal.expression,
          matchedCalls: selected.size,
        };
        break;
      }
    }
    const selectedKeys = new Set(
      [...selected].map((index) => argumentKey(calls[index]))
    );
    const exact = [...selectedKeys].map((obj) => 'args == ' + obj).join(' || ');
    const exactMatches = calls.filter((args) =>
      selectedKeys.has(argumentKey(args))
    ).length;
    if (pair) choices.unshift(pair);
    else if (exact.length <= 10000)
      choices.unshift({
        words:
          'Exact arguments of ' +
          (selected.size === 1
            ? 'the selected call'
            : 'the ' + selected.size + ' selected calls'),
        expression: exact,
        matchedCalls: exactMatches,
      });
  }
  return choices
    .filter((p) => (p.expression?.length || 0) <= 10000)
    .slice(0, 3);
}

/** Generate distinct examples from declared values or the shape of the input. */
export function schemaExamples(schema: InputSchema | null): Arguments[] {
  if (!schema) return [];
  function sample(field: InputSchema, index: number, depth: number): unknown {
    const choices = field.examples?.length ? field.examples : field.enum;
    if (choices?.length) return choices[index % choices.length];
    if ('const' in field) return field.const;
    if (index === 0 && 'default' in field) return field.default;
    if (depth > 6) return null;
    if (field.properties || field.type === 'object')
      return Object.fromEntries(
        Object.entries(field.properties || {}).map(([key, child]) => [
          key,
          sample(child, index, depth + 1),
        ])
      );
    if (field.type === 'array')
      return field.items ? [sample(field.items, index, depth + 1)] : [];
    if (field.type === 'boolean') return index % 2 === 0;
    if (['integer', 'number'].includes(field.type || ''))
      return Math.min(field.maximum ?? Infinity, (field.minimum ?? 0) + index);
    if (field.type === 'string') return ['example', 'sample', 'other'][index];
    return null;
  }
  const examples = [0, 1, 2]
    .map((i) => sample(schema, i, 0))
    .filter(
      (v): v is Arguments => !!v && typeof v === 'object' && !Array.isArray(v)
    );
  return [...new Map(examples.map((v) => [JSON.stringify(v), v])).values()];
}

/** Parse a bounded comparison in words. Only return a draft when the subject and units resolve. */
export function fromWords(
  text: string,
  tool: string,
  fields: string[],
  hints: RuleHint[],
  amounts: RuleAmount[],
  schema: InputSchema | null
): { proposal: Proposal; action?: RuleAction } | undefined {
  const input = text.trim().toLowerCase().replace(/[.!]$/, '');
  const suffix =
    /\s+(?:(?:need|needs|require|requires) approval|should be (allowed|denied)|can run)$/;
  const actionText = input.match(suffix);
  const action = actionText
    ? actionText[1] === 'allowed' || actionText[0].endsWith('can run')
      ? 'allow'
      : actionText[1] === 'denied'
        ? 'deny'
        : 'require_approval'
    : undefined;
  const clause = input.replace(suffix, '');
  if (/^(?:all|every) calls?$/.test(clause))
    return { proposal: everyCall, action };
  const match = clause.match(
    /^(.+?)\s+(over|above|under|below|at least|at most|is)\s+(\$?)(\d+(?:\.\d+)?)(?:\s+(dollars?|usd))?$/
  );
  if (!match) return;
  const [, subject, word, symbol, number, unit] = match;
  const singular = (s: string) => s.replace(/s$/, '');
  const hint = hints.find(
    (h) =>
      singular(h.intent.toLowerCase()) === singular(subject) ||
      singular(h.label.toLowerCase().replace(/^(a|an) /, '')) ===
        singular(subject)
  );
  const namesTool =
    singular(tool.toLowerCase().replace(/_/g, ' ')) === singular(subject);
  const field =
    fields.find((f) => f.toLowerCase() === subject) ||
    ((namesTool || hint) &&
      (amounts[0]?.argument || fields.find((f) => f === 'amount')));
  if (!field) return;
  const monetary = Boolean(symbol || unit);
  const money = amounts.find((a) => a.argument === field);
  const definition = field
    .split('.')
    .reduce<InputSchema | undefined>(
      (node, key) => node?.properties?.[key],
      schema ?? undefined
    );
  const cents = /\b(cents|minor units)\b/i.test(definition?.description || '');
  if (
    monetary &&
    !money &&
    !cents &&
    !/\b(dollars?|usd)\b/i.test(definition?.description || '')
  )
    return;
  const factor = monetary ? money?.minor_units || (cents ? 100 : 1) : 1;
  const operators: Record<string, Operator> = {
    over: '>',
    above: '>',
    under: '<',
    below: '<',
    'at least': '>=',
    'at most': '<=',
    is: '==',
  };
  const op = operators[word];
  const threshold = Number((Number(number) * factor).toFixed(8));
  if (!Number.isFinite(threshold)) return;
  const amount = comparison(field.split('.'), op, threshold);
  const parts: Proposal[] = hint
    ? [{ words: hint.label, expression: hint.condition }, amount]
    : [amount];
  if (monetary) {
    amount.words =
      field +
      ' ' +
      operatorWords[op] +
      ' $' +
      number +
      (factor === 1
        ? ''
        : ' (' + threshold + ' ' + (money?.units_label || 'cents') + ')');
    const currencyField = fields.find(
      (f) => f === 'currency' || f === field.replace(/amount$/, 'currency')
    );
    if (currencyField) {
      const currencySchema = currencyField
        .split('.')
        .reduce<InputSchema | undefined>(
          (node, key) => node?.properties?.[key],
          schema ?? undefined
        );
      const usd =
        currencySchema?.enum?.find((v) => String(v).toUpperCase() === 'USD') ??
        'USD';
      parts.push(comparison(currencyField.split('.'), '==', String(usd)));
    }
  }
  return {
    proposal: {
      words: parts.map((p) => p.words).join(' and '),
      expression: parts.map((p) => p.expression).join(' && '),
    },
    action,
  };
}
