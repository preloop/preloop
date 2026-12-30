import type { ApprovalRequest } from '../types';
import { approvalTarget } from './approval-question';
import { visibleLine } from './visible-text';

interface Amount {
  field: string;
  unit: string[];
  value: bigint;
  scale: number;
  index: number;
  count: number;
}

interface Batch {
  path: string;
  items: unknown[];
  summary: string[];
  hasAmounts: boolean;
  highest?: { index: number; label: string };
}

type Fields = Record<string, unknown>;

function fields(value: unknown): value is Fields {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/** Retain every qualifier. A hidden unit cannot inherit a visible currency. */
function unit(row: Fields, inherited: string[]): string[] {
  const labels = ['currency', 'unit', 'units']
    .filter((key) => key in row)
    .map((key) => {
      const value = row[key];
      return typeof value === 'string' &&
        value.trim() &&
        !/redacted|^\[|^\*+$/i.test(value)
        ? value
        : '(unit hidden)';
    });
  return labels.length ? labels : inherited;
}

const amountKeys = [
  'amount',
  'amount_minor',
  'total',
  'price',
  'refund_amount',
];
const LIMIT = 30;

/** Parse decimal strings exactly, including small numbers printed with an exponent. */
function decimal(input: unknown): Pick<Amount, 'value' | 'scale'> | null {
  if (typeof input === 'number') {
    if (
      !Number.isFinite(input) ||
      (Number.isInteger(input) && !Number.isSafeInteger(input))
    )
      return null;
  } else if (
    typeof input !== 'string' ||
    input.length > 512 ||
    !/^-?\d+(?:\.\d+)?$/.test(input)
  ) {
    return null;
  }
  const [mantissa, exponent = '0'] = String(input).split('e');
  const [whole, fraction = ''] = mantissa.split('.');
  return {
    value: BigInt(whole + fraction),
    scale: fraction.length - Number(exponent),
  };
}

/** Render a scaled integer without rounding or converting minor units. */
function display(value: bigint, scale: number): string {
  if (!scale) return String(value);
  const digits = String(value < 0n ? -value : value).padStart(scale + 1, '0');
  return (
    (value < 0n ? '-' : '') +
    digits.slice(0, -scale) +
    '.' +
    digits.slice(-scale)
  );
}

/** Group only values of the same field and unit, using a common decimal scale. */
function batchAmounts(
  items: unknown[],
  inherited: string[]
): Pick<Batch, 'summary' | 'highest' | 'hasAmounts'> {
  const values: Amount[] = [];
  let scale = 0;
  let unreadable = 0;
  let partial = 0;
  let hasField = false;
  items.forEach((row, index) => {
    const start = values.length;
    let missing = 0;
    if (fields(row)) {
      const suffix = unit(row, inherited);
      for (const field of amountKeys) {
        if (!Object.prototype.hasOwnProperty.call(row, field)) continue;
        hasField = true;
        const parsed = decimal(row[field]);
        if (!parsed) {
          missing++;
          continue;
        }
        scale = Math.max(scale, parsed.scale);
        values.push({ ...parsed, field, unit: suffix, index, count: 1 });
      }
    }
    if (start === values.length) unreadable++;
    else partial += missing;
  });
  const parts = [items.length + (items.length === 1 ? ' item' : ' items')];
  if (hasField && unreadable)
    parts.push(
      unreadable +
        (unreadable === 1 ? ' item has' : ' items have') +
        ' no readable amount'
    );
  if (partial)
    parts.push(partial + ' unreadable amount' + (partial === 1 ? '' : 's'));
  if (!values.length) return { hasAmounts: hasField, summary: parts };

  const groups = new Map<string, Amount>();
  for (const amount of values) {
    amount.value *= 10n ** BigInt(scale - amount.scale);
    const key = JSON.stringify([
      amount.field,
      amount.unit,
      String(amount.value),
    ]);
    const group = groups.get(key);
    if (group) {
      group.count++;
      group.scale = Math.max(group.scale, amount.scale);
    } else groups.set(key, amount);
  }
  const sorted = [...groups.values()].sort((a, b) =>
    a.value > b.value ? -1 : a.value < b.value ? 1 : a.index - b.index
  );
  const first = sorted[0];
  const sameField = sorted.every((a) => a.field === first.field);
  const comparable =
    sameField &&
    sorted.every(
      (a) =>
        a.unit.length === first.unit.length &&
        a.unit.every((name, i) => name === first.unit[i])
    );
  const suffix = visibleLine(first.unit.join(' '));
  const label = (a: Amount): string => {
    const value = display(a.value / 10n ** BigInt(scale - a.scale), a.scale);
    return [sameField ? '' : a.field, value, visibleLine(a.unit.join(' '))]
      .filter(Boolean)
      .join(' ');
  };
  if (sameField && first.field !== 'amount') parts.push(first.field);
  if (
    comparable &&
    suffix &&
    !first.unit.includes('(unit hidden)') &&
    !unreadable &&
    !partial
  ) {
    const sum = values.reduce((total, a) => total + a.value, 0n);
    parts.push('Total ' + display(sum, scale) + ' ' + suffix);
  }
  if (unreadable || partial) parts.push('Visible amounts');
  parts.push((comparable ? 'Highest ' : 'Highest number ') + label(first));
  let shown = sorted;
  if (sorted.length > LIMIT) {
    const last = sorted[sorted.length - 1];
    const omitted = sorted.length - LIMIT;
    parts.push((comparable ? 'Lowest ' : 'Lowest number ') + label(last));
    parts.push(
      omitted + ' distinct amount' + (omitted === 1 ? '' : 's') + ' not listed'
    );
    shown = [...sorted.slice(0, LIMIT - 1), last];
  }
  for (const a of shown)
    parts.push((a.count > 1 ? a.count + ' × ' : '') + label(a));
  return {
    hasAmounts: hasField,
    summary: parts,
    highest: { index: first.index, label: label(first) },
  };
}

/** Only a tool's inputs can describe a batch the reviewer is approving. */
export function hasToolArguments(request: ApprovalRequest): boolean {
  const target = approvalTarget(request);
  return (
    !request.is_question &&
    !request.rule_context?.reference_only &&
    !request.rule_context?.runner_flow &&
    request.tool_args?._preloop_reference !== true &&
    (!target || target === 'tool.args')
  );
}

/** Find batches inside REST bodies and other wrappers, including lists of groups. */
export function approvalBatches(args: Fields): Batch[] {
  const batches: Batch[] = [];
  const pending = [
    { value: args as unknown, path: '', inherited: [] as string[] },
  ];
  while (pending.length) {
    const { value, path, inherited } = pending.pop()!;
    if (Array.isArray(value)) {
      if (value.length)
        batches.push({
          path,
          items: value,
          ...batchAmounts(value, inherited),
        });
      value.forEach((item, index) => {
        if (item && typeof item === 'object')
          pending.push({
            value: item,
            path: path + '[' + index + ']',
            inherited,
          });
      });
    } else if (fields(value)) {
      const parentUnit = unit(value, inherited);
      for (const [key, child] of Object.entries(value)) {
        if (child && typeof child === 'object')
          pending.push({
            value: child,
            path: (path ? path + '.' : '') + visibleLine(key),
            inherited: parentUnit,
          });
      }
    }
  }
  return batches.sort((a, b) => Number(b.hasAmounts) - Number(a.hasAmounts));
}

/** Amount lines for compact cards, without unrelated lists such as tags. */
export function batchLines(args: Fields): string[] {
  return approvalBatches(args)
    .filter((batch) => batch.hasAmounts)
    .map((batch) => batch.path + ' · ' + batch.summary.join(' · '));
}
