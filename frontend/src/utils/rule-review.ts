import { approvalRouteLabel } from './approval-route-label';
import { html } from 'lit';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import type { ModelIORule } from '../api';
import { ruleActionMeta, ruleActionLabel } from './rule-actions';

export type Scope = '' | 'every' | 'matching';

export function ruleScope(
  scope: Scope,
  change: (value: Scope) => void,
  label = 'Scope'
) {
  return html`<sl-radio-group
    label=${label}
    data-testid="rule-scope"
    .value=${scope}
    @sl-change=${(event: Event) => change((event.target as HTMLInputElement).value as Scope)}
  >
    <sl-radio value="matching">Only matching calls</sl-radio>
    <sl-radio value="every">Every call</sl-radio>
  </sl-radio-group>`;
}

export function reviewToolRule(
  action: string,
  tool: string,
  server: string,
  expression: string | null,
  workflow?: string | null
) {
  const subject =
    expression?.trim() && !isEveryCall(expression)
      ? 'matching calls'
      : 'every call';
  const verb =
    action === 'require_approval'
      ? 'Require approval for'
      : ruleActionLabel(action);
  const route =
    action === 'require_approval' && workflow
      ? ` using ${approvalRouteLabel(workflow)}`
      : '';
  return `${verb} ${subject} to ${tool} on ${server}${route}.${subject === 'every call' ? ' No condition limits this rule.' : ''}`;
}

export function reviewModelRule(
  rule: ModelIORule,
  index = 0,
  defaultWorkflow?: string
) {
  const { action, expression } = rule.conditions[index];
  const subject =
    rule.target === 'model.request' ? 'model request' : 'model response';
  const verb =
    action === 'require_approval'
      ? 'Require approval for'
      : action === 'notify'
        ? 'Notify owners about'
        : ruleActionLabel(action);
  const scope = isEveryCall(expression) ? 'every' : 'each matching';
  const effect = () => {
    switch (action) {
      case 'redact':
        return rule.redact_upstream
          ? 'Rewrite the provider request and redact stored copies.'
          : 'Redact stored copies only.';
      case 'require_approval':
        return `Use ${approvalRouteLabel(rule.approval_workflow || defaultWorkflow || 'the default route')}.`;
      case 'deny':
        return rule.target === 'model.request'
          ? 'Stop the prompt before it reaches the provider.'
          : 'Withhold the provider reply.';
      case 'notify':
        return 'Other rules still apply.';
      default:
        return ruleActionMeta(action).description;
    }
  };
  return `${verb} ${scope} ${subject}. ${effect()}`;
}

export function isEveryCall(expression: string) {
  return /^true$/i.test(expression.trim());
}

export interface Comparison {
  field: string;
  operator: '==' | '!=' | 'contains';
  value: string;
}

export function comparisonExpression({
  field,
  operator,
  value,
}: Comparison): string {
  if (!field.trim() || !value) return '';
  // Treat both inputs as data, including argument names containing dots or quotes.
  const path = `args[${JSON.stringify(field.trim())}]`;
  const literal = JSON.stringify(value);
  return operator === 'contains'
    ? `${path}.contains(${literal})`
    : `${path} ${operator} ${literal}`;
}

// Catch common incomplete drafts locally. The server remains the syntax authority.
export function expressionError(expression: string): string {
  const source = expression.trim();
  if (!source) return 'Enter a condition or explicitly choose Every call.';
  if (isEveryCall(source))
    return 'This matches every call. Choose Every call to confirm.';
  if (/[=<>!&|+*/.,?-]$/.test(source))
    return 'Complete the condition after the operator.';
  const brackets: Record<string, string> = { ')': '(', ']': '[', '}': '{' };
  const stack: string[] = [];
  let quote = '';
  let escape = false;
  for (const char of source) {
    if (quote) {
      if (escape) escape = false;
      else if (char === '\\') escape = true;
      else if (char === quote) quote = '';
    } else if (char === '"' || char === "'") quote = char;
    else if ('([{'.includes(char)) stack.push(char);
    else if (brackets[char] && stack.pop() !== brackets[char])
      return 'Check the brackets in this condition.';
  }
  if (quote || stack.length)
    return 'Close the quote or bracket in this condition.';
  return '';
}
