/**
 * Helpers for the "Flow result" trigger (#1417): a flow that starts when
 * another flow's execution finishes, optionally gated on one result field.
 */
import type {
  FlowExecutionMatchOp,
  FlowExecutionMatchScalar,
  FlowExecutionTriggerStatus,
} from '../api';

export const CHAIN_TRIGGER_SOURCE = 'flow_execution';
export const CHAIN_TRIGGER_EVENT_TYPE = 'flow_execution_finished';

export const CHAIN_STATUSES: {
  value: FlowExecutionTriggerStatus;
  label: string;
}[] = [
  { value: 'succeeded', label: 'Succeeded' },
  { value: 'failed', label: 'Failed' },
];

export const CHAIN_MATCH_OPS: { value: FlowExecutionMatchOp; label: string }[] =
  [
    { value: 'eq', label: 'equals' },
    { value: 'ne', label: 'does not equal' },
    { value: 'in', label: 'is one of' },
    { value: 'gt', label: 'is greater than' },
    { value: 'gte', label: 'is at least' },
    { value: 'lt', label: 'is less than' },
    { value: 'lte', label: 'is at most' },
  ];

const ORDERING_OPS: FlowExecutionMatchOp[] = ['gt', 'gte', 'lt', 'lte'];

export function isOrderingOp(op: FlowExecutionMatchOp): boolean {
  return ORDERING_OPS.includes(op);
}

/**
 * One typed value: true/false/number, otherwise the text itself. "null" stays
 * text: the server refuses a null value, which could never match.
 */
export function parseMatchScalar(text: string): FlowExecutionMatchScalar {
  const trimmed = text.trim();
  if (trimmed === 'true') return true;
  if (trimmed === 'false') return false;
  if (trimmed !== '' && Number.isFinite(Number(trimmed)))
    return Number(trimmed);
  return trimmed;
}

/**
 * The typed condition value for `op`, or an error sentence.
 *
 * `in` reads a comma-separated list; the ordering ops need a number; the
 * equality ops take one scalar.
 */
export function parseMatchValue(
  op: FlowExecutionMatchOp,
  text: string
):
  | { value: FlowExecutionMatchScalar | FlowExecutionMatchScalar[] }
  | { error: string } {
  if (op === 'in') {
    const items = text
      .split(',')
      .map((item) => item.trim())
      .filter((item) => item !== '');
    if (items.length === 0) {
      return { error: 'List at least one value, separated by commas.' };
    }
    return { value: items.map(parseMatchScalar) };
  }
  if (isOrderingOp(op)) {
    const trimmed = text.trim();
    const number = Number(trimmed);
    if (trimmed === '' || !Number.isFinite(number)) {
      return { error: 'This comparison needs a number.' };
    }
    return { value: number };
  }
  if (text.trim() === '') {
    // A blank value would save a comparison with the empty string, which a
    // real result field almost never holds, so the chain would never start.
    return {
      error:
        'Enter a value to compare with, or clear the result field to start on every matching run.',
    };
  }
  return { value: parseMatchScalar(text) };
}

/** The value as the operator would type it back. */
export function formatMatchValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(formatMatchValue).join(', ');
  if (value === null) return 'null';
  if (value === undefined) return '';
  return String(value);
}

export type ChainErrorField = 'upstream' | 'on_status' | 'match';

/**
 * The chained-trigger field a server refusal names, if any.
 *
 * Refusals read like
 * `trigger_config.flow_execution.upstream_flow does not name a flow ...`.
 */
export function chainErrorField(
  message: string | null | undefined
): ChainErrorField | null {
  if (!message) return null;
  const found = message.match(/trigger_config\.flow_execution\.(\w+)/);
  if (!found) return null;
  const key = found[1];
  if (key === 'upstream_flow' || key === 'upstream_flow_id') return 'upstream';
  if (key === 'on_status') return 'on_status';
  if (key === 'match') return 'match';
  return null;
}
