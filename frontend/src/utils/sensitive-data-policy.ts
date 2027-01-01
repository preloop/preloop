/**
 * Form model for the Sensitive data tab of the Policies page.
 *
 * The tab edits only the `sensitive_data` block of the policy YAML. It owns
 * the rules whose id starts with `console-` (one per action) and the
 * `reference_only` entries it renders; every other rule, entry and key is
 * carried through untouched so a YAML author's work survives a console save.
 */
import { Document, isScalar, parseDocument, visit } from 'yaml';

export interface RestoreDestination {
  server: string;
  tool: string;
  arguments: string[];
}

export type TypeAction = 'notify' | 'redact' | 'deny';
export type ScopeMode = 'all' | 'agents' | 'targets' | 'except';
export type SensitiveTarget =
  'model.request' | 'model.response' | 'tool.args' | 'tool.result';
export type ApproverView = 'redacted' | 'original_until_decided';

export const ALL_TARGETS: SensitiveTarget[] = [
  'model.request',
  'model.response',
  'tool.args',
  'tool.result',
];

export const TARGET_LABELS: Record<SensitiveTarget, string> = {
  'model.request': 'Prompts',
  'model.response': 'Model replies',
  'tool.args': 'Tool inputs',
  'tool.result': 'Tool results',
};

/** Who gets the live copy of each direction. Model replies have no entry: the
 * server can only redact their stored copy. */
const RECEIVERS: [SensitiveTarget, string, string][] = [
  ['tool.args', 'the tool', 'inputs'],
  ['tool.result', 'the agent', 'results'],
  ['model.request', 'the model provider', 'prompts'],
];

/** True when `redact_upstream` can apply to one of these directions. */
export function canRedactLive(on: SensitiveTarget[]): boolean {
  return RECEIVERS.some(([target]) => on.includes(target));
}

/** "the tool and the agent", optionally with the direction in brackets. */
export function receivers(on: SensitiveTarget[], detailed = false): string {
  return list(
    RECEIVERS.filter(([target]) => on.includes(target)).map(
      ([, who, what]) => who + (detailed ? ` (${what})` : '')
    )
  );
}

export const ACTION_ORDER: TypeAction[] = ['deny', 'redact', 'notify'];

export const ACTION_LABELS: Record<TypeAction, string> = {
  notify: 'Detect only',
  redact: 'Redact',
  deny: 'Block',
};

/** Rule ids the console writes; everything else belongs to YAML authors. */
export const CONSOLE_RULE_PREFIX = 'console-';

export interface CustomPatternForm {
  name: string;
  regex: string;
}

export interface KeywordListForm {
  name: string;
  terms: string[];
}

export interface Scope {
  exclude_tools?: { server: string; tool: string }[];
  exclude_servers?: string[];
  agents: string[];
  tools: string[];
  servers: string[];
}

export interface ReferenceOnlyForm {
  scopeMode?: ScopeMode;
  id: string;
  scope: Scope;
  keepFields: string[];
  approverView: ApproverView;
}

export interface ClassifierCategoryForm {
  name: string;
  description: string;
}

export interface ClassifierExampleForm {
  text: string;
  verdict: 'sensitive' | 'clean';
  /** Category of a sensitive example; ignored for clean ones. */
  category: string;
}

/**
 * The fields of `sensitive_data.detectors.classifiers[]` the console edits
 * (#2760 §12). Other fields (timeout_ms, scan_roles, keep_warm, ...) are
 * carried through unchanged on save.
 */
export interface ClassifierForm {
  name: string;
  model: string;
  policy: string;
  categories: ClassifierCategoryForm[];
  examples: ClassifierExampleForm[];
  threshold: number;
}

/** Server default for `threshold`; written only when it differs or was set. */
export const CLASSIFIER_DEFAULT_THRESHOLD = 0.7;
export const MAX_CLASSIFIERS = 10;
export const MAX_CLASSIFIER_POLICY_CHARS = 4000;
export const MAX_CLASSIFIER_CATEGORIES = 16;
export const MAX_CLASSIFIER_EXAMPLES = 20;
export const MAX_CLASSIFIER_EXAMPLE_CHARS = 1000;
/** Built in to the template; operators cannot declare it. */
export const CLASSIFIER_MANIPULATION_CATEGORY = 'classifier_manipulation';

export function emptyClassifier(): ClassifierForm {
  return {
    name: '',
    model: '',
    policy: '',
    categories: [{ name: '', description: '' }],
    examples: [],
    threshold: CLASSIFIER_DEFAULT_THRESHOLD,
  };
}

/** A data type a hand-written (non-console) rule already acts on. */
export interface HandWrittenCoverage {
  exceptions?: string;
  ruleId: string;
  action: string;
}

export interface SensitiveDataForm {
  types: Record<string, TypeAction>;
  /**
   * Types covered by enabled hand-written rules. Read-only in the form: the
   * console never adds them to its own rules, so ticking cannot duplicate
   * a rule the policy author wrote (#2824).
   */
  handWritten: Record<string, HandWrittenCoverage>;
  locales: string[];
  customPatterns: CustomPatternForm[];
  keywords: KeywordListForm[];
  scopeMode: ScopeMode;
  scope: Scope;
  on: SensitiveTarget[];
  /** `redact_upstream` of the console's redact rule. */
  redactLive: boolean;
  restoreTo: RestoreDestination[];
  referenceOnly: ReferenceOnlyForm[];
  classifiers: ClassifierForm[];
}

type Json = Record<string, any>;

function isObject(value: unknown): value is Json {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function clone<T>(value: T): T {
  return value === undefined ? value : JSON.parse(JSON.stringify(value));
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => String(item)) : [];
}

export function readScope(raw: unknown): Scope {
  const scope = isObject(raw) ? raw : {};
  return {
    agents: strings(scope.agents),
    tools: strings(scope.tools),
    servers: strings(scope.servers),
    ...(Array.isArray(scope.exclude_tools) && scope.exclude_tools.length
      ? { exclude_tools: clone(scope.exclude_tools) }
      : {}),
    ...(strings(scope.exclude_servers).length
      ? { exclude_servers: strings(scope.exclude_servers) }
      : {}),
  };
}

export function hasExceptions(scope: Partial<Scope>): boolean {
  return !!(scope.exclude_servers?.length || scope.exclude_tools?.length);
}

export function scopeLabel(scope: Partial<Scope>): string {
  const limits = [
    scope.tools?.join(', ') || 'All tools',
    scope.servers?.length ? 'on ' + scope.servers.join(', ') : '',
  ]
    .filter(Boolean)
    .join(' ');
  const exceptions = [
    ...(scope.exclude_tools || []).map(
      (route) => route.tool + ' (' + route.server + ')'
    ),
    ...(scope.exclude_servers || []).map((server) => 'server ' + server),
  ];
  return [
    limits || 'All tools',
    exceptions.length ? 'except ' + exceptions.join(', ') : '',
    scope.agents?.length ? 'for ' + scope.agents.join(', ') : '',
  ]
    .filter(Boolean)
    .join(' ');
}

export function scopeMode(scope: Scope): ScopeMode {
  if (scope.tools.length || scope.servers.length) return 'targets';
  if (hasExceptions(scope)) return 'except';
  if (scope.agents.length) return 'agents';
  return 'all';
}

export function emptyForm(): SensitiveDataForm {
  return {
    types: {},
    handWritten: {},
    locales: [],
    customPatterns: [],
    keywords: [],
    scopeMode: 'all',
    scope: { agents: [], tools: [], servers: [] },
    on: [...ALL_TARGETS],
    redactLive: false,
    restoreTo: [],
    referenceOnly: [],
    classifiers: [],
  };
}

function isConsoleRule(rule: unknown): rule is Json {
  return (
    isObject(rule) &&
    typeof rule.id === 'string' &&
    rule.id.startsWith(CONSOLE_RULE_PREFIX)
  );
}

/** Build the form state from a stored `sensitive_data` block. */
export function blockToForm(block: unknown): SensitiveDataForm {
  const form = emptyForm();
  if (!isObject(block)) return form;
  const detectors = isObject(block.detectors) ? block.detectors : {};
  form.locales = strings(detectors.locales);
  form.customPatterns = (
    Array.isArray(detectors.custom_patterns) ? detectors.custom_patterns : []
  )
    .filter(isObject)
    .map((item) => ({
      name: String(item.name ?? ''),
      regex: String(item.regex ?? ''),
    }));
  form.keywords = (Array.isArray(detectors.keywords) ? detectors.keywords : [])
    .filter(isObject)
    .map((item) => ({
      name: String(item.name ?? ''),
      terms: strings(item.terms),
    }));

  form.classifiers = (
    Array.isArray(detectors.classifiers) ? detectors.classifiers : []
  )
    .filter(isObject)
    .map((item) => readClassifier(item));

  const allRules: Json[] = (
    Array.isArray(block.rules) ? block.rules : []
  ).filter(isObject);
  for (const rule of allRules) {
    if (rule.enabled === false) continue;
    if (String(rule.id ?? '').startsWith(CONSOLE_RULE_PREFIX)) continue;
    for (const type of strings(rule.types)) {
      if (type in form.handWritten) continue;
      const scope = readScope(rule.scope);
      form.handWritten[type] = {
        ...(hasExceptions(scope) ? { exceptions: scopeLabel(scope) } : {}),
        ruleId: String(rule.id ?? ''),
        action: String(rule.action ?? ''),
      };
    }
  }
  const rules = allRules.filter(isConsoleRule);
  let shared: Json | undefined;
  for (const action of ACTION_ORDER) {
    const rule = rules.find(
      (item) => item.id === `${CONSOLE_RULE_PREFIX}${action}`
    );
    if (!rule || rule.enabled === false) continue;
    shared = shared ?? rule;
    if (action === 'redact') {
      form.redactLive = rule.redact_upstream === true;
      if (Array.isArray(rule.restore_to))
        form.restoreTo = clone(rule.restore_to);
    }
    for (const type of strings(rule.types)) {
      if (!(type in form.types)) form.types[type] = action;
    }
  }
  if (shared) {
    const on = strings(shared.on).filter((item): item is SensitiveTarget =>
      (ALL_TARGETS as string[]).includes(item)
    );
    form.on = on.length ? on : [...ALL_TARGETS];
    form.scope = readScope(shared.scope);
    form.scopeMode = scopeMode(form.scope);
  }

  form.referenceOnly = (
    Array.isArray(block.reference_only) ? block.reference_only : []
  )
    .filter(isObject)
    .map((item) => ({
      id: String(item.id ?? ''),
      scope: readScope(item.scope),
      keepFields: strings(item.keep_fields),
      approverView:
        item.approver_view === 'original_until_decided'
          ? 'original_until_decided'
          : 'redacted',
    }));
  return form;
}

function readClassifier(item: Json): ClassifierForm {
  const threshold = Number(item.threshold);
  return {
    name: String(item.name ?? ''),
    model: String(item.model ?? ''),
    policy: String(item.policy ?? ''),
    categories: (Array.isArray(item.categories) ? item.categories : [])
      .filter(isObject)
      .map((category) => ({
        name: String(category.name ?? ''),
        description: String(category.description ?? ''),
      })),
    examples: (Array.isArray(item.examples) ? item.examples : [])
      .filter(isObject)
      .map((example) => ({
        text: String(example.text ?? ''),
        verdict: example.verdict === 'sensitive' ? 'sensitive' : 'clean',
        category: example.category ? String(example.category) : '',
      })),
    threshold: Number.isFinite(threshold)
      ? threshold
      : CLASSIFIER_DEFAULT_THRESHOLD,
  };
}

function writeClassifier(target: Json, item: ClassifierForm) {
  target.model = item.model.trim();
  target.policy = item.policy;
  target.categories = item.categories
    .filter((category) => category.name.trim())
    .map((category) => ({
      name: category.name.trim(),
      description: category.description.trim(),
    }));
  const examples = item.examples
    .filter((example) => example.text.trim())
    .map((example) =>
      example.verdict === 'sensitive'
        ? {
            text: example.text,
            verdict: 'sensitive',
            category: example.category.trim(),
          }
        : { text: example.text, verdict: 'clean' }
    );
  if (examples.length) target.examples = examples;
  else delete target.examples;
  // The export leaves the default out; write it only when it differs or
  // was written before, so an untouched save is a no-op.
  if (
    item.threshold !== CLASSIFIER_DEFAULT_THRESHOLD ||
    'threshold' in target
  ) {
    target.threshold = item.threshold;
  }
}

function writeScope(target: Json, scope: Scope) {
  const out: Json = isObject(target.scope) ? { ...target.scope } : {};
  for (const key of [
    'agents',
    'tools',
    'servers',
    'exclude_tools',
    'exclude_servers',
  ] as const) {
    if (scope[key]?.length) out[key] = [...scope[key]];
    else delete out[key];
  }
  if (Object.keys(out).length) target.scope = out;
  else delete target.scope;
}

function effectiveScope(form: SensitiveDataForm): Scope {
  if (form.scopeMode === 'targets') return form.scope;
  const scope: Scope = { agents: form.scope.agents, tools: [], servers: [] };
  if (form.scopeMode === 'except') {
    scope.exclude_tools = form.scope.exclude_tools;
    scope.exclude_servers = form.scope.exclude_servers;
  }
  return scope;
}

/** Merge entries by name so fields the form does not show survive. */
function mergeNamed<T extends { name: string }>(
  previous: unknown,
  items: T[],
  write: (target: Json, item: T) => void
): Json[] {
  const old = (Array.isArray(previous) ? previous : []).filter(isObject);
  return items
    .filter((item) => item.name.trim())
    .map((item) => {
      const base = clone(old.find((entry) => entry.name === item.name)) ?? {};
      base.name = item.name.trim();
      write(base, item);
      return base;
    });
}

/**
 * Apply the form to a stored block and return the new block, or `null` when
 * nothing is left (the key is then dropped from the document).
 */
export function formToBlock(
  form: SensitiveDataForm,
  original: unknown
): Json | null {
  const block: Json = isObject(original) ? clone(original) : {};

  const detectors: Json = isObject(block.detectors) ? block.detectors : {};
  if (form.locales.length) detectors.locales = [...form.locales];
  else delete detectors.locales;
  const patterns = mergeNamed(
    detectors.custom_patterns,
    form.customPatterns,
    (target, item) => {
      target.regex = item.regex;
    }
  );
  if (patterns.length) detectors.custom_patterns = patterns;
  else delete detectors.custom_patterns;
  const keywords = mergeNamed(
    detectors.keywords,
    form.keywords.map((item) => ({
      ...item,
      terms: item.terms.map((term) => term.trim()).filter(Boolean),
    })),
    (target, item) => {
      target.terms = item.terms;
    }
  );
  if (keywords.length) detectors.keywords = keywords;
  else delete detectors.keywords;
  const classifiers = mergeNamed(
    detectors.classifiers,
    form.classifiers,
    writeClassifier
  );
  if (classifiers.length) detectors.classifiers = classifiers;
  else delete detectors.classifiers;
  if (Object.keys(detectors).length) block.detectors = detectors;
  else delete block.detectors;

  const previousRules = (Array.isArray(block.rules) ? block.rules : []).filter(
    (rule: unknown) => isObject(rule)
  ) as Json[];
  const kept = previousRules.filter((rule) => !isConsoleRule(rule));
  const scope = effectiveScope(form);
  // A file can contain different scopes for each action. Preserve each one
  // unless the editor actually changed the shared selection.
  const priorScope = effectiveScope(blockToForm(original));
  const scopeChanged = JSON.stringify(scope) !== JSON.stringify(priorScope);
  // A type a hand-written rule covers joins a console rule only if a console
  // rule already listed it: that keeps what is stored, and never adds a
  // second rule for the same type.
  const storedConsoleTypes = new Set(
    previousRules.filter(isConsoleRule).flatMap((rule) => strings(rule.types))
  );
  const consoleRules: Json[] = [];
  for (const action of ACTION_ORDER) {
    const types = Object.keys(form.types).filter(
      (type) =>
        form.types[type] === action &&
        (!(type in form.handWritten) || storedConsoleTypes.has(type))
    );
    if (!types.length) continue;
    const id = `${CONSOLE_RULE_PREFIX}${action}`;
    const rule: Json = clone(previousRules.find((item) => item.id === id)) ?? {
      id,
    };
    rule.id = id;
    delete rule.enabled;
    rule.on = [...form.on];
    rule.types = types;
    rule.action = action;
    if (scopeChanged || !previousRules.some((item) => item.id === id))
      writeScope(rule, scope);
    if (action === 'redact' && form.redactLive && canRedactLive(form.on)) {
      rule.redact_upstream = true;
    } else if (action !== 'redact' || rule.redact_upstream) {
      delete rule.redact_upstream;
    }
    if (
      rule.redact_upstream &&
      form.on.includes('tool.result') &&
      types.some((t) => t === 'email' || t === 'phone') &&
      form.restoreTo.length
    ) {
      rule.restore_to = clone(form.restoreTo);
    } else delete rule.restore_to;
    consoleRules.push(rule);
  }
  const rules = [...consoleRules, ...kept];
  if (rules.length) block.rules = rules;
  else delete block.rules;

  const previousRefs = (
    Array.isArray(block.reference_only) ? block.reference_only : []
  ).filter(isObject);
  const refs = form.referenceOnly
    .filter((entry) => entry.id.trim())
    .map((entry) => {
      const base: Json =
        clone(previousRefs.find((item) => item.id === entry.id)) ?? {};
      base.id = entry.id.trim();
      writeScope(base, entry.scope);
      const fields = entry.keepFields.map((f) => f.trim()).filter(Boolean);
      if (fields.length) base.keep_fields = fields;
      else delete base.keep_fields;
      // `redacted` is the server default and the export leaves it out;
      // write it only when it was written before, so a save is a no-op.
      if (entry.approverView === 'redacted' && !('approver_view' in base)) {
        delete base.approver_view;
      } else {
        base.approver_view = entry.approverView;
      }
      return base;
    });
  if (refs.length) block.reference_only = refs;
  else delete block.reference_only;

  return Object.keys(block).length ? block : null;
}

/**
 * A custom pattern or keyword list was renamed: move its action to the new
 * name so the console rule never lists a type the document no longer
 * defines. A cleared name drops the action.
 */
export function rekeyType(
  form: SensitiveDataForm,
  previous: string,
  next: string
) {
  const from = previous.trim();
  const to = next.trim();
  if (from === to) return;
  const action = form.types[from];
  delete form.types[from];
  if (action && to) form.types[to] = action;
}

/** Read the `sensitive_data` block out of a full policy document. */
export function readSensitiveData(policyYaml: string): unknown {
  if (!policyYaml.trim()) return undefined;
  const doc = parseDocument(policyYaml);
  if (doc.errors.length) throw new Error(doc.errors[0].message);
  const value = doc.toJS();
  return isObject(value) ? value.sensitive_data : undefined;
}

/**
 * Replace only the `sensitive_data` key of the policy document. Every
 * other key, comment and ordering is left as the export produced it.
 */
export function withSensitiveData(
  policyYaml: string,
  block: Json | null
): string {
  const doc = parseDocument(policyYaml.trim() ? policyYaml : '{}');
  if (doc.errors.length) throw new Error(doc.errors[0].message);
  if (block === null) {
    doc.delete('sensitive_data');
  } else {
    doc.set('sensitive_data', doc.createNode(block));
  }
  quoteYaml11Booleans(doc);
  return doc.toString();
}

/** YAML of the block alone, for the read-only preview. */
export function blockYaml(block: Json | null): string {
  if (!block) return '';
  const doc = new Document({ sensitive_data: block });
  quoteYaml11Booleans(doc);
  return doc.toString();
}

/**
 * The server reads policy YAML as YAML 1.1, where a bare `on`, `off`, `yes`
 * or `no` is a boolean. The rule key `on` must stay a string, so quote
 * every such scalar the console writes.
 */
const YAML11_BOOLEANS = /^(?:y|n|yes|no|on|off)$/i;

function quoteYaml11Booleans(doc: Document) {
  visit(doc, {
    Scalar(_key, node) {
      if (
        isScalar(node) &&
        typeof node.value === 'string' &&
        YAML11_BOOLEANS.test(node.value)
      ) {
        node.type = 'QUOTE_DOUBLE';
      }
    },
  });
}

/**
 * JSONPath subset accepted by reference-only logging. Same pattern as
 * KEEP_FIELD_RE in the server's policy schema: dotted keys, [n] and [*],
 * rooted at $ (tool arguments) or $result (tool result).
 */
const JSON_PATH_RE =
  /^\$(?:result)?(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[\d+\]|\[\*\])+$/;

/** Server cap on keep_fields per reference-only entry. */
export const MAX_KEEP_FIELDS = 32;

export function isValidJsonPath(path: string): boolean {
  return JSON_PATH_RE.test(path.trim());
}

/**
 * Server TYPE_NAME_RE: one leading letter, then up to 63 more, so 1-64
 * characters. Custom pattern and keyword names cannot shadow a built-in.
 */
const TYPE_NAME_RE = /^[a-z][a-z0-9_]{0,63}$/;

function incompleteSelection(
  scope: Scope,
  mode?: ScopeMode
): string | undefined {
  if (mode === 'except' && !hasExceptions(scope))
    return 'Choose a tool or server to exclude.';
  if (mode === 'targets' && !scope.tools.length && !scope.servers.length)
    return 'Pick at least one tool or server.';
  if (mode === 'agents' && !scope.agents.length)
    return 'Pick at least one agent.';
  return undefined;
}

/** Problems the user must fix before Save, keyed for inline display. */
export function formErrors(
  form: SensitiveDataForm,
  builtinIds: Iterable<string> = []
): Record<string, string> {
  const reserved = new Set(builtinIds);
  const errors: Record<string, string> = {};
  if (
    form.redactLive &&
    form.on.includes('tool.result') &&
    [form.types.email, form.types.phone].includes('redact') &&
    form.restoreTo.some(
      (r) =>
        !r.tool.trim() ||
        !r.server.trim() ||
        !r.arguments.length ||
        r.arguments.some((a) => !a.trim())
    )
  ) {
    errors.restore = 'Enter a server, tool and argument for each destination.';
  }
  form.referenceOnly.forEach((entry, index) => {
    if (!entry.id.trim()) {
      errors[`ref-${index}-id`] = 'Give this entry a name.';
    }
    const problem = incompleteSelection(entry.scope, entry.scopeMode);
    if (problem) {
      errors[`ref-${index}-scope`] = problem;
    } else if (
      !entry.scope.tools.length &&
      !entry.scope.servers.length &&
      !entry.scope.agents.length &&
      !hasExceptions(entry.scope)
    ) {
      errors[`ref-${index}-scope`] =
        'Pick at least one tool, server or agent, otherwise every call is reference only.';
    }
    if (entry.keepFields.filter((f) => f.trim()).length > MAX_KEEP_FIELDS) {
      errors[`ref-${index}-fields`] =
        `Keep at most ${MAX_KEEP_FIELDS} fields per entry.`;
    }
    entry.keepFields.forEach((field, fieldIndex) => {
      if (field.trim() && !isValidJsonPath(field)) {
        errors[`ref-${index}-field-${fieldIndex}`] =
          'Use a path like $.consent_id, $.items[0].id or $result.consent_id.';
      }
    });
  });
  const names = new Set<string>();
  [...form.customPatterns, ...form.keywords].forEach((item, index) => {
    const name = item.name.trim();
    if (!name) return;
    if (!TYPE_NAME_RE.test(name)) {
      errors[`name-${index}-${name}`] =
        `"${name}" must be 1-64 lower case letters, digits and underscores.`;
    } else if (reserved.has(name)) {
      errors[`name-${index}-${name}`] =
        `"${name}" is a built-in type; pick another name.`;
    } else if (names.has(name)) {
      errors[`name-${index}-${name}`] = `"${name}" is used twice.`;
    }
    names.add(name);
  });
  const classifierNames = new Set<string>();
  form.classifiers.forEach((item, index) => {
    const name = item.name.trim();
    const key = `classifier-${index}`;
    if (!TYPE_NAME_RE.test(name)) {
      errors[`${key}-name`] =
        'Use 1-64 lower case letters, digits and underscores.';
    } else if (classifierNames.has(name)) {
      errors[`${key}-name`] = `"${name}" is used twice.`;
    }
    classifierNames.add(name);
    if (!item.model.trim()) {
      errors[`${key}-model`] = 'Pick a local model.';
    }
    if (!item.policy.trim()) {
      errors[`${key}-policy`] = 'Describe what counts as sensitive.';
    } else if (item.policy.length > MAX_CLASSIFIER_POLICY_CHARS) {
      errors[`${key}-policy`] =
        `Keep the policy under ${MAX_CLASSIFIER_POLICY_CHARS} characters.`;
    }
    const categories = item.categories.filter((c) => c.name.trim());
    if (!categories.length) {
      errors[`${key}-categories`] = 'Add at least one category.';
    } else if (categories.length > MAX_CLASSIFIER_CATEGORIES) {
      errors[`${key}-categories`] =
        `Use at most ${MAX_CLASSIFIER_CATEGORIES} categories.`;
    }
    const seen = new Set<string>();
    categories.forEach((category, categoryIndex) => {
      const categoryName = category.name.trim();
      if (
        !TYPE_NAME_RE.test(categoryName) ||
        categoryName === CLASSIFIER_MANIPULATION_CATEGORY ||
        seen.has(categoryName)
      ) {
        errors[`${key}-category-${categoryIndex}`] =
          categoryName === CLASSIFIER_MANIPULATION_CATEGORY
            ? 'This category is built in.'
            : seen.has(categoryName)
              ? `"${categoryName}" is used twice.`
              : 'Use lower case letters, digits and underscores.';
      } else if (!category.description.trim()) {
        errors[`${key}-category-${categoryIndex}`] = 'Describe this category.';
      }
      seen.add(categoryName);
    });
    if (item.examples.length > MAX_CLASSIFIER_EXAMPLES) {
      errors[`${key}-examples`] =
        `Use at most ${MAX_CLASSIFIER_EXAMPLES} examples.`;
    }
    item.examples.forEach((example, exampleIndex) => {
      if (example.text.length > MAX_CLASSIFIER_EXAMPLE_CHARS) {
        errors[`${key}-example-${exampleIndex}`] =
          `Keep examples under ${MAX_CLASSIFIER_EXAMPLE_CHARS} characters.`;
      } else if (
        example.text.trim() &&
        example.verdict === 'sensitive' &&
        !seen.has(example.category.trim()) &&
        example.category.trim() !== CLASSIFIER_MANIPULATION_CATEGORY
      ) {
        errors[`${key}-example-${exampleIndex}`] =
          'Pick one of the categories above.';
      }
    });
    if (
      !Number.isFinite(item.threshold) ||
      item.threshold < 0 ||
      item.threshold > 1
    ) {
      errors[`${key}-threshold`] = 'Use a number from 0 to 1.';
    }
  });
  if (Object.keys(form.types).length && !form.on.length) {
    errors.on = 'Pick at least one place to check.';
  }
  const problem = incompleteSelection(form.scope, form.scopeMode);
  if (problem) errors.scope = problem;
  return errors;
}

function list(items: string[]): string {
  if (items.length <= 1) return items.join('');
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

/** Plain-language description of what the form will do. */
export function summarize(
  form: SensitiveDataForm,
  labels: Record<string, string> = {}
): string {
  const sentences: string[] = [];
  const where = form.on.map((item) => TARGET_LABELS[item].toLowerCase());
  const whereText =
    where.length === ALL_TARGETS.length ? '' : ` in ${list(where)}`;
  let scopeText = '';
  if (form.scope.agents.length) {
    scopeText = ` for ${list(form.scope.agents.map((id) => labels[id] ?? id))}`;
  }
  if (form.scopeMode === 'targets') {
    const names = [...form.scope.tools, ...form.scope.servers];
    if (names.length) scopeText += ` on ${list(names)}`;
  }
  if (hasExceptions(effectiveScope(form))) {
    sentences.push(scopeLabel(effectiveScope(form)) + '.');
    scopeText = '';
  }
  const name = (type: string) => labels[type] ?? type.replace(/_/g, ' ');
  for (const action of ACTION_ORDER) {
    const types = Object.keys(form.types).filter(
      (type) => form.types[type] === action
    );
    if (!types.length) continue;
    const subject = `${list(types.map(name))} matches${whereText}${scopeText}`;
    if (action === 'deny') {
      sentences.push(`${capitalize(subject)} are blocked.`);
    } else if (action === 'redact') {
      sentences.push(
        `${capitalize(subject)} are stored as ${list(
          types.map((type) => `[REDACTED:${type}]`)
        )}.`
      );
      if (form.redactLive && canRedactLive(form.on)) {
        if (
          form.on.includes('tool.result') &&
          types.some((t) => t === 'email' || t === 'phone')
        ) {
          for (const route of form.restoreTo) {
            sentences.push(
              `Restore matching placeholders for ${route.server} / ${route.tool} in ${route.arguments.join(', ')}.`
            );
          }
        }
        const who = receivers(form.on);
        sentences.push(
          `${capitalize(who)} ${
            who.includes(' and ') ? 'get' : 'gets'
          } the placeholder instead of the value.`
        );
      }
    } else {
      sentences.push(`${capitalize(subject)} are reported but left as is.`);
    }
  }
  // Types only a hand-written rule covers: say so, so the Summary does not
  // read as if the page sets nothing while a row shows the type covered.
  const byRule = new Map<string, string[]>();
  for (const [type, coverage] of Object.entries(form.handWritten)) {
    if (type in form.types) continue;
    byRule.set(coverage.ruleId, [...(byRule.get(coverage.ruleId) ?? []), type]);
  }
  for (const [ruleId, types] of byRule) {
    sentences.push(
      `${capitalize(list(types.map(name)))} matches are handled by the rule ${
        ruleId || 'without an id'
      } in the policy file.`
    );
  }
  for (const entry of form.referenceOnly) {
    const targets = [
      ...entry.scope.tools,
      ...entry.scope.servers,
      ...entry.scope.agents.map((id) => labels[id] ?? id),
    ];
    if (hasExceptions(entry.scope))
      targets.splice(0, targets.length, scopeLabel(entry.scope));
    if (!targets.length) continue;
    const fields = entry.keepFields
      .map((field) => {
        const trimmed = field.trim();
        const fromResult = /^\$result[.[]/.test(trimmed);
        const path = trimmed.replace(/^\$(?:result)?\.?/, '');
        return fromResult && path ? `${path} (from the result)` : path;
      })
      .filter(Boolean);
    const keep = fields.length
      ? `only ${list(fields)} and a fingerprint`
      : 'only a fingerprint';
    sentences.push(`Calls to ${list(targets)} keep ${keep}.`);
  }
  if (!sentences.length) {
    return 'No sensitive data rules are set from this page.';
  }
  return sentences.join(' ');
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export interface MatchSpan {
  type: string;
  start: number;
  end: number;
}

/**
 * The action each type gets under the whole policy: the console's own
 * choice, else a hand-written rule's when its action is one the console
 * knows. Used by the test preview so "Stored as" matches the policy.
 */
export function effectiveTypes(
  form: SensitiveDataForm
): Record<string, TypeAction> {
  const types: Record<string, TypeAction> = {};
  for (const [type, coverage] of Object.entries(form.handWritten)) {
    if ((ACTION_ORDER as string[]).includes(coverage.action)) {
      types[type] = coverage.action as TypeAction;
    }
  }
  return { ...types, ...form.types };
}

/**
 * Every type the policy acts on, for the test request: console types and
 * every type a hand-written rule covers, whatever its action, so the test
 * scans what the Summary says is handled.
 */
export function scannedTypes(form: SensitiveDataForm): string[] {
  return [
    ...new Set([...Object.keys(form.types), ...Object.keys(form.handWritten)]),
  ];
}

/**
 * What the stores keep for `text` under the form's actions: blocked calls
 * store nothing, redact types become `[REDACTED:<type>]`, detect-only types
 * stay as written.
 */
export function storedForm(
  text: string,
  matches: MatchSpan[],
  types: Record<string, TypeAction>
): { blocked: boolean; text: string } {
  if (matches.some((match) => types[match.type] === 'deny')) {
    return { blocked: true, text: '' };
  }
  const redact = matches
    .filter((match) => types[match.type] === 'redact')
    .sort((a, b) => a.start - b.start);
  let out = '';
  let cursor = 0;
  for (const match of redact) {
    if (match.start < cursor) continue;
    out += text.slice(cursor, match.start) + `[REDACTED:${match.type}]`;
    cursor = match.end;
  }
  return { blocked: false, text: out + text.slice(cursor) };
}

/** Split `text` into plain and matched segments for highlighting. */
export function segments(
  text: string,
  matches: MatchSpan[]
): { text: string; type?: string }[] {
  const out: { text: string; type?: string }[] = [];
  let cursor = 0;
  for (const match of [...matches].sort((a, b) => a.start - b.start)) {
    if (match.start < cursor) continue;
    if (match.start > cursor)
      out.push({ text: text.slice(cursor, match.start) });
    out.push({ text: text.slice(match.start, match.end), type: match.type });
    cursor = match.end;
  }
  if (cursor < text.length) out.push({ text: text.slice(cursor) });
  return out;
}
