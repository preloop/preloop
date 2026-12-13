/**
 * Plain words for tool rules, and the argument paths a rule can test.
 *
 * The rule editor builds conditions from the tool's input schema and shows
 * the rule as one sentence ("When any agent calls Stripe stripe_api_write
 * for a refund: ask for approval using Default Approval Workflow."). The
 * same sentence comes back from the AI rule author, so a person reads one
 * shape whichever way the rule was made.
 */

export const CODE_RULE_GUIDANCE =
  'Argument rules cannot reliably distinguish reads from writes in free-form code. Use an inspection preset when available, or choose whether to require approval for every call.';

/** One argument path a condition can read, from a tool's input schema. */
export interface SchemaPath {
  path: string;
  type?: string;
  description?: string;
  /** Values the schema lists (enum, examples, or true/false). */
  suggestions: string[];
  /** An object without listed properties: any key below it is allowed. */
  freeForm: boolean;
}

/** Argument values on a tool that mean a common intent ("a refund"). */
export interface RuleHint {
  intent: string;
  label: string;
  tool: string;
  argument: string;
  values?: unknown[] | null;
  equals?: unknown;
  condition: string;
}

/** A money argument in the smallest currency unit (5000 = 50.00). */
export interface RuleAmount {
  tool: string;
  argument: string;
  minor_units: number;
  units_label: string;
}

const ORDER_WORDS: Record<string, string> = {
  '>': 'over',
  '>=': 'at least',
  '<': 'under',
  '<=': 'at most',
};

/** A condition as the builder holds it. */
export interface WordsCondition {
  field: string;
  operator: string;
  value: string;
}

const MAX_DEPTH = 3;

/**
 * Every argument path a condition can test, nested objects included.
 *
 * @param schema A JSON schema for the tool's input.
 * @returns Paths in schema order, parents before children.
 */
export function schemaPaths(schema: any): SchemaPath[] {
  const out: SchemaPath[] = [];
  const walk = (node: any, prefix: string, depth: number) => {
    const properties = node?.properties;
    if (!properties || typeof properties !== 'object') return;
    for (const [name, child] of Object.entries<any>(properties)) {
      if (!child || typeof child !== 'object') continue;
      const path = prefix ? `${prefix}.${name}` : name;
      const type = Array.isArray(child.type) ? child.type[0] : child.type;
      const suggestions: string[] = [];
      for (const list of [child.enum, child.examples]) {
        if (Array.isArray(list)) {
          for (const v of list) {
            if (['string', 'number', 'boolean'].includes(typeof v)) {
              suggestions.push(String(v));
            }
          }
        }
      }
      if (type === 'boolean' && suggestions.length === 0) {
        suggestions.push('true', 'false');
      }
      const hasChildren =
        child.properties && Object.keys(child.properties).length > 0;
      out.push({
        path,
        type,
        description:
          typeof child.description === 'string'
            ? child.description.split('\n')[0]
            : undefined,
        suggestions: [...new Set(suggestions)],
        freeForm: type === 'object' && !hasChildren,
      });
      if (hasChildren && depth < MAX_DEPTH) walk(child, path, depth + 1);
    }
  };
  walk(schema, '', 1);
  return out;
}

/** Split "a, b, c" into values, dropping empties. */
export function splitValues(value: string): string[] {
  return value
    .split(',')
    .map((v) => v.trim())
    .filter((v) => v.length > 0);
}

function sameSet(a: unknown[], b: unknown[]): boolean {
  const left = new Set(a.map(String));
  const right = new Set(b.map(String));
  return left.size === right.size && [...left].every((v) => right.has(v));
}

function listWords(values: string[], limit = 3): string {
  const shown = values.slice(0, limit).join(', ');
  const rest = values.length - limit;
  return rest > 0 ? `${shown} and ${rest} more` : shown;
}

const OPERATOR_WORDS: Record<string, string> = {
  '==': 'is',
  '!=': 'is not',
  '>': 'is more than',
  '>=': 'is at least',
  '<': 'is less than',
  '<=': 'is at most',
  contains: 'contains',
  starts_with: 'starts with',
  ends_with: 'ends with',
  matches: 'matches',
  glob: 'matches the path pattern',
};

/**
 * Plain words for one condition: "for a refund" or "when livemode is true".
 *
 * @param condition The builder's condition.
 * @param hints Known intents for the tool.
 * @returns A phrase, empty for an incomplete condition.
 */
export function describeCondition(
  condition: WordsCondition,
  hints: RuleHint[] = [],
  amounts: RuleAmount[] = []
): string {
  const { field, operator, value } = condition;
  if (!field || value === '') return '';
  const amount = amounts.find((a) => a.argument === field);
  if (amount && ORDER_WORDS[operator] && !isNaN(Number(value))) {
    const main = (Number(value) / amount.minor_units).toFixed(2);
    return `when the amount is ${ORDER_WORDS[operator]} ${main} in the payment's currency (${value} ${amount.units_label})`;
  }
  if (operator === 'in') {
    const values = splitValues(value);
    const hint = hints.find(
      (h) => h.argument === field && h.values && sameSet(h.values, values)
    );
    if (hint) return `for ${hint.label}`;
    return `when ${field} is one of ${listWords(values)}`;
  }
  if (operator === '==') {
    const hint = hints.find(
      (h) =>
        h.argument === field && !h.values && String(h.equals) === value.trim()
    );
    if (hint) return `for ${hint.label}`;
  }
  return `when ${field} ${OPERATOR_WORDS[operator] || operator} ${value}`;
}

/** Plain words for a rule action. */
export function describeAction(action: string, workflowName?: string | null) {
  if (action === 'require_approval') {
    return `ask for approval using ${workflowName || 'the default approval workflow'}`;
  }
  if (action === 'deny') return 'block the call';
  return 'let it run without approval';
}

/**
 * The whole rule as one sentence.
 *
 * @returns e.g. "When any agent calls Stripe stripe_api_write for a refund:
 *   ask for approval using Default Approval Workflow."
 */
export function describeRuleSentence(options: {
  serverLabel?: string;
  toolName: string;
  action: string;
  workflowName?: string | null;
  conditions: WordsCondition[];
  joiner?: 'AND' | 'OR';
  hints?: RuleHint[];
  amounts?: RuleAmount[];
  celExpression?: string;
}): string {
  const subject = `When any agent calls ${
    options.serverLabel ? `${options.serverLabel} ` : ''
  }${options.toolName}`;
  let phrase = '';
  if (options.celExpression && options.celExpression.trim()) {
    phrase = `when ${options.celExpression.trim()}`;
  } else {
    const parts = options.conditions
      .map((c) => describeCondition(c, options.hints, options.amounts))
      .filter(Boolean);
    phrase = parts.join(options.joiner === 'OR' ? ' or ' : ' and ');
  }
  const head = phrase ? `${subject} ${phrase}` : subject;
  return `${head}: ${describeAction(options.action, options.workflowName)}.`;
}

/**
 * The arguments a rule's condition read, with the values a call sent.
 *
 * @param expression The matched rule's condition.
 * @param args The call's arguments.
 * @returns `[path, value]` pairs for paths present in the call.
 */
export function testedArguments(
  expression: string | null | undefined,
  args: Record<string, unknown> | null | undefined
): [string, string][] {
  if (!expression || !args) return [];
  const paths = [
    ...new Set(
      Array.from(
        expression.matchAll(/\bargs\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)/g)
      ).map((m) => m[1])
    ),
  ];
  const out: [string, string][] = [];
  for (const path of paths) {
    const value = path
      .split('.')
      .reduce<any>(
        (node, key) =>
          node && typeof node === 'object' ? node[key] : undefined,
        args
      );
    if (value === undefined) continue;
    out.push([path, typeof value === 'string' ? value : JSON.stringify(value)]);
  }
  return out;
}

/** CEL when the expression uses CEL functions or operators. */
export function conditionTypeFor(expr: string): 'cel' | 'simple' {
  if (!expr) return 'simple';
  const lower = expr.toLowerCase();
  const celFunctions = [
    'contains(',
    'startswith(',
    'endswith(',
    'matches(',
    'exists(',
    'all(',
    'filter(',
    'map(',
    'size(',
    'type(',
    'has(',
    '.in(',
    ' in ',
  ];
  if (celFunctions.some((fn) => lower.includes(fn))) return 'cel';
  if (/&&|\|\||\?|\[|\{|(?<!=)!(?!=)/.test(expr)) return 'cel';
  return 'simple';
}
