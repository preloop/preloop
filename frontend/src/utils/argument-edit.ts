import type { ApprovalEditForm, ArgumentChange } from '../types';
import { visibleText } from './visible-text';

/**
 * The fields of a held call, as a person corrects them before approving.
 *
 * Every field is edited as text and read back by its kind, so a half-typed
 * number is still there after an error. The server checks everything again:
 * this only catches what a person can fix before pressing Approve.
 */

export type FieldKind =
  'text' | 'number' | 'integer' | 'boolean' | 'choice' | 'json';

export interface ArgumentField {
  name: string;
  kind: FieldKind;
  /** A text that needs more than one line. */
  long: boolean;
  /** The values to choose from, for a choice. */
  options: unknown[];
  /** The value now. Undefined when the call does not have this argument. */
  value: unknown;
  /** What the agent sent, when a person changed it since. */
  sent?: { value: unknown };
  /** The call may leave it out. */
  optional: boolean;
  /** An empty field means "no value" and not an empty text. */
  nullable: boolean;
  description: string;
  /** Why it cannot be changed. */
  fixed: string;
}

/** What a person typed: the text of each touched field, or null to leave it out. */
export type DraftTexts = Record<string, string | null>;

export interface DraftChanges {
  edited: Record<string, unknown>;
  removed: string[];
  /** What is wrong, by argument. */
  errors: Record<string, string>;
  /** Every argument that differs from the call as it is now. */
  names: string[];
}

const LONG_NAME =
  /(^|_)(body|text|message|content|description|comment|reply|note|prompt|query)s?$/i;

type Schema = Record<string, unknown>;

/** The name of an argument is the agent's: "constructor" is one like any other. */
export const hasOwn = (object: object, name: string): boolean =>
  Object.prototype.hasOwnProperty.call(object, name);

/** The one type that is not null, and whether null is allowed as well. */
function typeOf(schema: Schema): { type: string; nullable: boolean } {
  const variants = (schema.anyOf ?? schema.oneOf) as Schema[] | undefined;
  const types = Array.isArray(schema.type)
    ? (schema.type as string[])
    : schema.type
      ? [schema.type as string]
      : Array.isArray(variants)
        ? variants.map((item) => String(item?.type ?? ''))
        : [];
  const real = types.filter((type) => type !== 'null');
  return {
    type: real.length === 1 ? real[0] : '',
    nullable: real.length < types.length,
  };
}

function typeOfValue(value: unknown): string {
  if (typeof value === 'number')
    return Number.isInteger(value) ? 'integer' : 'number';
  if (typeof value === 'string' || typeof value === 'boolean')
    return typeof value;
  return 'json';
}

function fieldKind(schema: Schema, value: unknown): FieldKind {
  if (Array.isArray(schema.enum) && schema.enum.length) return 'choice';
  const { type } = typeOf(schema);
  const known =
    type ||
    (value == null
      ? 'json'
      : typeof value === 'number'
        ? 'number'
        : typeOfValue(value));
  // A value of another type than the definition says is only shown exactly as JSON.
  const fits =
    value == null ||
    typeOfValue(value) === known ||
    (known === 'number' && typeof value === 'number');
  if (!fits) return 'json';
  switch (known) {
    case 'string':
      return 'text';
    case 'number':
    case 'integer':
    case 'boolean':
      return known;
    default:
      return 'json';
  }
}

/** The fields of a form: what the call has, and what it could have. */
export function fieldsOf(form: ApprovalEditForm): ArgumentField[] {
  const properties = (form.schema?.properties ?? {}) as Record<string, Schema>;
  const required = new Set((form.schema?.required as string[]) ?? []);
  const has = (name: string): boolean => hasOwn(form.arguments, name);
  const sent = new Map((form.changes ?? []).map((item) => [item.name, item]));
  const names = [
    ...Object.keys(form.arguments),
    ...Object.keys(properties).filter((name) => !has(name)),
  ];
  return names.map((name) => {
    const found = hasOwn(properties, name) ? properties[name] : {};
    const schema = found && typeof found === 'object' ? found : {};
    const value = has(name) ? form.arguments[name] : undefined;
    const kind = fieldKind(schema, value);
    const before = sent.get(name);
    return {
      name,
      kind,
      value,
      long:
        kind === 'json' ||
        LONG_NAME.test(name) ||
        (typeof value === 'string' &&
          (value.length > 60 || /[\n\r]/.test(value))),
      options: kind === 'choice' ? (schema.enum as unknown[]) : [],
      ...(before && {
        sent: { value: before.added ? undefined : before.before },
      }),
      optional: !required.has(name),
      nullable: typeOf(schema).nullable,
      description:
        typeof schema.description === 'string' ? schema.description : '',
      fixed: form.fixed?.[name] ?? '',
    };
  });
}

/** Arguments the agent sent and a person left out since have no value now. */
export const isSet = (field: ArgumentField, texts: DraftTexts): boolean =>
  hasOwn(texts, field.name)
    ? texts[field.name] !== null
    : field.value !== undefined;

/** The value in the text of its control. */
export function textOf(field: ArgumentField): string {
  const { kind, value } = field;
  if (value === undefined) return kind === 'choice' ? '' : '';
  if (kind === 'choice')
    return String(
      field.options.findIndex(
        (item) => JSON.stringify(item) === JSON.stringify(value)
      )
    );
  if (kind === 'json') return JSON.stringify(value, null, 2);
  if (value === null) return '';
  // As a text area gives it back, or every untouched field would read as changed.
  return String(value).replace(/\r\n?/g, '\n');
}

/** A value on screen: hidden characters written out, never cut. */
export function shownValue(value: unknown): string {
  if (value === undefined) return 'not set';
  if (value === null) return 'no value';
  if (value === '') return 'empty';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return visibleText(
    typeof value === 'string' ? value : JSON.stringify(value, null, 1)
  );
}

function hasUnsafeNumber(value: unknown): boolean {
  if (typeof value === 'number')
    return (
      !Number.isFinite(value) ||
      (Number.isInteger(value) && !Number.isSafeInteger(value))
    );
  return (
    !!value &&
    typeof value === 'object' &&
    Object.values(value).some(hasUnsafeNumber)
  );
}

const TOO_LONG = 'This number is too long to keep every digit in a browser.';

/** Read a control. Throws with the sentence for the person. */
export function readField(field: ArgumentField, text: string): unknown {
  switch (field.kind) {
    case 'text':
      if (!text && field.nullable && field.value === null) return null;
      // A text area only has line feeds. Keep the line ends of the original.
      return typeof field.value === 'string' &&
        /\r\n/.test(field.value) &&
        !/(^|[^\r])\n/.test(field.value)
        ? text.replace(/\n/g, '\r\n')
        : text;
    case 'number':
    case 'integer': {
      const typed = text.trim();
      if (!typed && field.nullable) return null;
      const number = Number(typed);
      if (!/^-?\d+(\.\d+)?(e[+-]?\d+)?$/i.test(typed) || !isFinite(number))
        throw new Error('Enter a number, for example 120.5.');
      if (field.kind === 'integer' && !Number.isInteger(number))
        throw new Error('Enter a whole number.');
      if (hasUnsafeNumber(number)) throw new Error(TOO_LONG);
      return number;
    }
    case 'boolean':
      if (text !== 'true' && text !== 'false')
        throw new Error('Choose Yes or No.');
      return text === 'true';
    case 'choice': {
      const index = text === '' ? -1 : Number(text);
      if (!(index in field.options))
        throw new Error('Choose one of the values.');
      return field.options[index];
    }
    case 'json': {
      let value: unknown;
      try {
        value = JSON.parse(text);
      } catch (error) {
        const why = (error as Error).message.replace(/^JSON\.parse: /, '');
        throw new Error(`This is not valid JSON: ${why}`);
      }
      if (hasUnsafeNumber(value)) throw new Error(TOO_LONG);
      return value;
    }
  }
}

const same = (left: unknown, right: unknown): boolean =>
  JSON.stringify(left) === JSON.stringify(right);

/** What the typed texts change, compared with the call as it is now. */
export function changesOf(
  fields: readonly ArgumentField[],
  texts: DraftTexts
): DraftChanges {
  const changes: DraftChanges = {
    edited: {},
    removed: [],
    errors: {},
    names: [],
  };
  for (const field of fields) {
    if (!hasOwn(texts, field.name) || field.fixed) continue;
    const text = texts[field.name];
    if (text === null) {
      if (field.value === undefined) continue;
      changes.removed.push(field.name);
      changes.names.push(field.name);
      continue;
    }
    if (field.value !== undefined && text === textOf(field)) continue;
    try {
      const value = readField(field, text);
      if (field.value !== undefined && same(value, field.value)) continue;
      // An own key, whatever its name is.
      Object.defineProperty(changes.edited, field.name, {
        value,
        enumerable: true,
        configurable: true,
        writable: true,
      });
    } catch (error) {
      changes.errors[field.name] = (error as Error).message;
    }
    changes.names.push(field.name);
  }
  return changes;
}

/** "to", "amount and note", "to, amount and 3 more". */
export function namesInWords(names: readonly string[]): string {
  const shown = names.map((name) => visibleText(name));
  if (shown.length > 3)
    return `${shown.slice(0, 2).join(', ')} and ${shown.length - 2} more`;
  return shown.length > 1
    ? `${shown.slice(0, -1).join(', ')} and ${shown[shown.length - 1]}`
    : (shown[0] ?? '');
}

/** A change in one line, for a place that lists them. */
export const changeTexts = (
  change: ArgumentChange
): { before: string; after: string } => ({
  before: change.added ? 'not set' : shownValue(change.before),
  after: change.removed ? 'left out' : shownValue(change.after),
});
