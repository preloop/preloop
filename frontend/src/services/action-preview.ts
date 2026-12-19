/** Read-only presentation of server-resolved consequences. Render as text. */
import type { Action } from './action-catalogue';

export interface AccessSample {
  call: string;
  sign_in: string;
  rule: string;
  decider: string;
  decision:
    'allow' | 'deny' | 'require_approval' | 'notify' | 'redact' | 'unknown';
}

export interface Consequence {
  sentence: string;
  samples: readonly AccessSample[];
}

/** Use the authorized projection and rule evaluations from the page or plan. */
export function previewAction(
  action: Pick<Action, 'preview'>,
  resolved: Record<string, string | number>,
  samples: readonly AccessSample[] = []
): Consequence {
  const sentence = action.preview.sentence.replace(
    /\{(\w+)\}/g,
    (_, field: string) => {
      const value = resolved[field];
      if (
        !Object.prototype.hasOwnProperty.call(resolved, field) ||
        !String(value ?? '').trim()
      ) {
        throw new Error('Unresolved preview field ' + field);
      }
      return String(value);
    }
  );
  if (action.preview.what_this_allows && !samples.length) {
    throw new Error('Missing access evaluation');
  }
  if (
    samples.length > 5 ||
    samples.some(
      (sample) =>
        !sample.call.trim() ||
        !sample.sign_in.trim() ||
        !sample.rule.trim() ||
        !sample.decider.trim() ||
        !sample.decision
    )
  ) {
    throw new Error('Invalid access evaluation');
  }
  return { sentence, samples };
}

type Fields = Record<string, unknown>;

interface FieldChange {
  field: string;
  before: unknown;
  after: unknown;
}

/** JSON objects are unordered. Array order and an explicit null are significant. */
function equalValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  return (
    Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(
      (key) =>
        Object.prototype.hasOwnProperty.call(b, key) &&
        equalValue((a as Fields)[key], (b as Fields)[key])
    )
  );
}

/** Compare flattened, authorized states after applying domain update semantics. */
export function previewFields(
  method: string,
  target: string,
  before: Fields,
  after: Fields,
  secretFields: readonly string[] = []
): { method: string; target: string; changes: FieldChange[] } {
  if (!target?.trim() || !before || !after)
    throw new Error('Cannot verify change');
  const changes: FieldChange[] = [];
  for (const field of new Set([
    ...Object.keys(before),
    ...Object.keys(after),
  ])) {
    const was = Object.prototype.hasOwnProperty.call(before, field);
    const now = Object.prototype.hasOwnProperty.call(after, field);
    if (was === now && equalValue(before[field], after[field])) continue;
    const secret = secretFields.includes(field);
    changes.push({
      field,
      before: !was ? 'Absent' : secret ? 'Hidden' : before[field],
      after: !now
        ? 'Removed'
        : secret
          ? was
            ? 'Replaced'
            : 'Set'
          : after[field],
    });
  }
  return { method, target, changes };
}
