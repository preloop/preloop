import type { ModelIORule } from '../api';
import type { RuleDraft } from './rule-journey';

/**
 * Ready-made model rules. Picking one sets everything that has to agree:
 * which side of the call to match, the detectors that produce the facts, the
 * condition that reads those facts, and a suggested action.
 */
export const MODEL_IO_PRESETS = [
  {
    id: 'block-pii-prompts',
    label: 'Block PII in prompts',
    summary: 'Scan prompts for personal data and refuse the request.',
    target: 'model.request' as const,
    action: 'deny' as const,
    expression: 'pii.found == true',
    detectPii: true,
    detectInjection: false,
    detectModeration: false,
  },
  {
    id: 'flag-injection',
    label: 'Flag prompt injection',
    summary: 'Send likely injection attempts to a human instead of the model.',
    target: 'model.request' as const,
    action: 'require_approval' as const,
    expression: 'injection.score > 0.7',
    detectPii: false,
    detectInjection: true,
    detectModeration: false,
  },
  {
    id: 'block-flagged-completions',
    label: 'Block flagged completions',
    summary: 'Scan what the model returns and refuse moderated content.',
    target: 'model.response' as const,
    action: 'deny' as const,
    expression: 'moderation.flagged == true',
    detectPii: false,
    detectInjection: false,
    detectModeration: true,
  },
];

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

export const detectorFacts = {
  pii: ['Personal data', 'pii.found, pii.types_found'],
  injection: [
    'Prompt injection',
    'injection.score, injection.matched_patterns',
  ],
  moderation: ['Moderation', 'moderation.flagged, moderation.categories'],
  classifier: [
    'Classifier',
    'classifier.flagged, classifier.categories, classifier.confidence',
  ],
} as const;

export function loadModelDraft(
  rule: ModelIORule,
  workflow: string
): Partial<RuleDraft> {
  const [first] = rule.conditions;
  if (!first) throw new Error('This rule has no editable condition.');
  return {
    target: rule.target,
    modelId: rule.id,
    enabled: rule.enabled !== false,
    description: rule.description || '',
    action: first.action,
    modelMode: first.expression.trim() === 'true' ? 'every' : 'conditions',
    modelExpression: first.expression,
    language:
      first.condition_type === 'simple' &&
      conditionTypeFor(first.expression) === 'cel'
        ? 'auto'
        : first.condition_type || 'auto',
    detectors: rule.detectors || {},
    rewrite: !!rule.redact_upstream,
    timeout: rule.on_detector_timeout || 'deny',
    workflow,
    reached: 3,
  };
}

/** A PUT replaces the rule. Preserve imported settings and subsequent conditions. */
export function buildModelRule(
  d: RuleDraft,
  expression: string,
  workflow?: string,
  stored?: ModelIORule
): ModelIORule {
  if (d.target === 'tool') throw new Error('Choose a model target.');
  // Only an explicit change away from the last Ask clears the saved route.
  const removesApproval =
    stored?.conditions[0]?.action === 'require_approval' &&
    !stored.conditions.slice(1).some((c) => c.action === 'require_approval');
  return {
    ...stored,
    id: stored?.id || d.modelId.trim() || 'draft',
    target: d.target,
    enabled: d.enabled,
    description: d.description.trim() || null,
    approval_workflow:
      d.action === 'require_approval'
        ? workflow
        : removesApproval
          ? null
          : (stored?.approval_workflow ?? null),
    detectors: d.detectors,
    on_detector_timeout: d.timeout,
    redact_upstream: d.target === 'model.request' && d.rewrite,
    conditions: [
      {
        ...stored?.conditions[0],
        action: d.action,
        expression,
        condition_type:
          d.language === 'auto' ? conditionTypeFor(expression) : d.language,
      },
      ...(stored?.conditions.slice(1) || []).map((c) => ({
        ...c,
        condition_type:
          c.condition_type === 'cel'
            ? ('cel' as const)
            : conditionTypeFor(c.expression),
      })),
    ],
  };
}
