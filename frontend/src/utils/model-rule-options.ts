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
