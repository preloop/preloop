import { visibleLine } from './visible-text';

interface Amount {
  label: string;
  count: number;
  magnitude: number;
  index: number;
}

interface Batch {
  path: string;
  items: unknown[];
  amounts: Amount[];
  unreadable: number;
}

type Fields = Record<string, unknown>;

function fields(value: unknown): value is Fields {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function unit(row: Fields, inherited: string): string {
  const value = row.currency ?? row.unit ?? row.units;
  return typeof value === 'string' ? visibleLine(value) : inherited;
}

const amountKeys = [
  'amount',
  'amount_minor',
  'total',
  'price',
  'refund_amount',
];

/** Order by raw magnitude for display only. Never convert or add unlike units. */
function batchAmounts(
  items: unknown[],
  inherited: string
): Pick<Batch, 'amounts' | 'unreadable'> {
  let hasAmountField = false;
  let readable = 0;
  const groups = new Map<string, Amount>();
  items.forEach((row, index) => {
    if (!fields(row)) return;
    const suffix = unit(row, inherited);
    let found = false;
    for (const key of amountKeys) {
      if (!Object.prototype.hasOwnProperty.call(row, key)) continue;
      hasAmountField = true;
      const value = row[key];
      if (
        !Number.isFinite(value) &&
        !(typeof value === 'string' && /^-?\d+(?:\.\d+)?$/.test(value))
      )
        continue;
      found = true;
      const label = key + ' ' + value + (suffix ? ' ' + suffix : '');
      const group = groups.get(label);
      if (group) group.count++;
      else
        groups.set(label, {
          label,
          count: 1,
          magnitude: Math.abs(Number(value)),
          index,
        });
    }
    if (found) readable++;
  });
  return {
    amounts: [...groups.values()].sort(
      (a, b) => b.magnitude - a.magnitude || a.count - b.count
    ),
    unreadable: hasAmountField ? items.length - readable : 0,
  };
}

/** Find batches inside REST bodies and other wrappers, including lists of groups. */
export function approvalBatches(args: Fields): Batch[] {
  const batches: Batch[] = [];
  const pending = [{ value: args as unknown, path: '', inherited: '' }];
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
  return batches.sort(
    (a, b) => Number(!!b.amounts.length) - Number(!!a.amounts.length)
  );
}
