import type {
  AccessRule,
  ModelIORule,
  RecentToolCall,
  RuleAction,
} from '../api';
import type { Tool } from '../components/tool-card';
import {
  type ArgumentCondition,
  expressionFor,
  parseConditions,
} from './rule-page-draft';
import { complete } from '../services/form-drafts';
import { schemaPaths, type SchemaPath } from './rule-words';

export const steps = ['scope', 'when', 'decision', 'check'] as const;
export type Step = (typeof steps)[number];
export type Target = 'tool' | ModelIORule['target'];
export type Mode = 'every' | 'conditions' | 'words' | 'call' | 'expression';
export type Decision = ModelIORule['conditions'][number]['action'];

export interface CallerScope {
  kind: 'agent' | 'client' | 'member';
  id: string;
  label: string;
}

export interface RuleDraft {
  caller?: CallerScope;
  approval_behavior?: AccessRule['approval_behavior'];
  target: Target;
  keys: string[];
  mode: Mode;
  rows: ArgumentCondition[];
  join: 'AND' | 'OR';
  expression: string;
  words: string;
  proposed?: string;
  proposedAction?: Decision;
  proposedWorkflow?: string | null;
  proposedWriteWarning?: string | null;
  proposalScope?: string;
  checks?: string[];
  warnings?: string[];
  language: 'auto' | 'simple' | 'cel';
  rewrite: boolean;
  timeout: 'allow' | 'deny';
  matches?: Record<
    string,
    { operator: 'startsWith' | 'contains'; text?: string }
  >;
  callId?: string;
  fields: string[];
  action: Decision;
  workflow: string;
  description: string;
  enabled: boolean;
  modelId: string;
  modelMode: 'every' | 'conditions';
  modelExpression: string;
  detectors: NonNullable<ModelIORule['detectors']>;
  reached: number;
}

export function toolKey(t: Tool): string {
  return JSON.stringify([t.source, t.source_id, t.name]);
}

export function pathsFor(t: Tool): SchemaPath[] {
  return schemaPaths(
    t.schema?.properties
      ? t.schema
      : t.schema?.input || { properties: t.parameters }
  );
}

export function sharedPaths(tools: Tool[]): SchemaPath[] {
  if (!tools.length) return [];
  const [first, ...others] = tools.map(pathsFor);
  return first.filter((field) =>
    others.every((paths) =>
      paths.some((p) => p.path === field.path && p.type === field.type)
    )
  );
}

export function initialDraft(tool?: Tool, rule?: AccessRule): RuleDraft {
  const expression = rule?.condition_expression || '';
  const paths = tool ? pathsFor(tool) : [];
  const candidate = parseConditions(expression, paths);
  const parsed = candidate?.rows.every((row) =>
    paths.some(
      (p) =>
        p.path === row.field &&
        (row.key !== undefined ? p.freeForm : (p.type || 'string') === row.type)
    )
  )
    ? candidate
    : null;
  return {
    target: 'tool',
    keys: tool ? [toolKey(tool)] : [],
    mode:
      !expression || expression.trim().toLowerCase() === 'true'
        ? 'every'
        : parsed
          ? 'conditions'
          : 'expression',
    rows: parsed?.rows || [],
    join: parsed?.join || 'AND',
    expression,
    words: '',
    fields: [],
    action: rule?.action || 'require_approval',
    approval_behavior: rule?.approval_behavior,
    workflow: rule?.approval_workflow_id || tool?.approval_workflow_id || '',
    enabled: rule?.is_enabled ?? true,
    description: rule?.description || '',
    language: 'auto',
    rewrite: false,
    timeout: 'deny',
    modelId: '',
    modelMode: 'every',
    modelExpression: '',
    detectors: {},
    reached: rule ? 3 : tool ? 1 : 0,
  };
}

export function classSelection(tools: Tool[], server: string): Tool[] {
  return tools.filter(
    (t) =>
      t.source === 'mcp' && t.source_id === server && t.read_only_hint !== true
  );
}

export function isToolDecision(action: Decision): action is RuleAction {
  return ['allow', 'require_approval', 'deny'].includes(action);
}

/** Keep call arguments out of history and storage. Resolve them against the fresh sample. */
export function expressionForDraft(
  d: RuleDraft,
  tools: Tool[],
  call?: RecentToolCall
): string | null {
  const expression = draftExpression(d, tools, call);
  return expression && complete(expression);
}

function draftExpression(
  d: RuleDraft,
  tools: Tool[],
  call?: RecentToolCall
): string | null {
  if (d.target !== 'tool') {
    if (d.modelMode === 'every') return 'true';
    if (!d.modelExpression.trim()) throw new Error('Enter a model condition.');
    return d.modelExpression.trim();
  }
  if (d.mode === 'every') return null;
  if (d.mode === 'call') {
    if (!call || tools.length !== 1)
      throw new Error('Choose a past call for one tool.');
    if (!d.fields.length)
      throw new Error('Select at least one argument or choose Every call.');
    return d.fields
      .map((key) => {
        if (!Object.prototype.hasOwnProperty.call(call.arguments, key))
          throw new Error('The selected argument is unavailable.');
        const match = d.matches?.[key];
        if (
          match &&
          typeof call.arguments[key] === 'string' &&
          Object.prototype.hasOwnProperty.call(d.matches!, key)
        ) {
          const text = match.text ?? call.arguments[key].slice(0, 32);
          if (!text)
            throw new Error('Enter text for each selected string match.');
          return (
            'args[' +
            JSON.stringify(key) +
            '].' +
            match.operator +
            '(' +
            JSON.stringify(text) +
            ')'
          );
        }
        return (
          'args[' +
          JSON.stringify(key) +
          '] == ' +
          JSON.stringify(call.arguments[key])
        );
      })
      .join(' && ');
  }
  if (d.mode === 'words') {
    if (d.proposed === undefined || d.proposalScope !== JSON.stringify(d.keys))
      throw new Error('Draft and check the description for this scope.');
    return d.proposed || null;
  }
  if (d.mode === 'expression') {
    if (!d.expression.trim()) throw new Error('Enter an expression.');
    return d.expression.trim();
  }
  if (!d.rows.length) throw new Error('Add a condition.');
  const paths = sharedPaths(tools);
  return d.rows
    .map((row) => {
      if (
        (paths.length || tools.length !== 1) &&
        !paths.some(
          (p) =>
            p.path === row.field &&
            (row.key !== undefined
              ? p.freeForm
              : (p.type || 'string') === row.type)
        )
      )
        throw new Error('Choose an argument shared by all selected tools.');
      return expressionFor(row);
    })
    .join(d.join === 'AND' ? ' && ' : ' || ');
}

export function longArgument(value: unknown): boolean {
  return (
    JSON.stringify(value).length > 96 ||
    (typeof value === 'string' && value.includes('\n'))
  );
}

export function defaultFields(args: Record<string, unknown>): string[] {
  return Object.keys(args).filter((key) => !longArgument(args[key]));
}
