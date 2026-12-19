/** Only the public input shape crosses the preview boundary. */
export const INPUT_TYPES = {
  string: 'Text',
  integer: 'Whole number',
  number: 'Number',
  boolean: 'True or false',
  array: 'List',
  object: 'Object',
  null: 'Null',
} as const;

export type ArgumentType = keyof typeof INPUT_TYPES;

export interface SampleField {
  name: string;
  types: ArgumentType[];
  required: boolean;
  minor_units: boolean;
}

export interface SampleSchema {
  revision: string;
  fields: SampleField[] | null;
  additional: boolean;
  requires_secret: boolean;
}

export interface SampleValue {
  name: string;
  value: string;
  type: ArgumentType;
}

export function blankValues(schema: SampleSchema | null): SampleValue[] {
  return (schema?.fields ?? []).map(({ name, types }) => ({
    name,
    value: '',
    type: types[0] ?? 'string',
  }));
}

export function fieldLabel(field: SampleField): string {
  const name = field.name
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ');
  const title = name.charAt(0).toUpperCase() + name.slice(1);
  if (!field.minor_units) return title;
  return (
    title.replace(/ (minor( units?)?|cents|pence)$/i, '') + ' in minor units'
  );
}

const currencies = (
  Intl as typeof Intl & {
    supportedValuesOf?: (key: 'currency') => string[];
  }
).supportedValuesOf?.('currency');

function currency(name: string): boolean {
  return /^(currency|currency_?code)$/i.test(name);
}

export function example(field: SampleField, type: ArgumentType): string {
  if (field.minor_units) return '24000';
  if (currency(field.name)) return 'GBP';
  switch (type) {
    case 'array':
      return '["sample"]';
    case 'object':
      return '{"item": "sample"}';
    case 'integer':
      return '12';
    case 'number':
      return '12.5';
    default:
      return 'Sample text';
  }
}

const sensitive =
  /password|passwd|passphrase|^(pwd|keys?|auth|sealed_args)$|bearer|api[_-]?key|authorization|credential|secret|private[_-]?key|token|recovery[_-]?code|cookie|signature|signed[_-]?url|webhook[_-]?url|^_preloop_/i;

function includesSecret(value: unknown): boolean {
  return (
    !!value &&
    typeof value === 'object' &&
    Object.entries(value).some(
      ([name, v]) => sensitive.test(name) || includesSecret(v)
    )
  );
}

function parse(type: ArgumentType, value: string, label: string): unknown {
  if (type === 'string') return value;
  if (type === 'boolean' && (value === 'true' || value === 'false'))
    return value === 'true';

  if (type === 'number' || type === 'integer') {
    const n = Number(value);
    if (
      /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value) &&
      Number.isFinite(n) &&
      (Number.isSafeInteger(n) || (type === 'number' && !Number.isInteger(n)))
    )
      return n;
  }
  if (type === 'array' || type === 'object') {
    let parsed: unknown;
    try {
      parsed = JSON.parse(value);
    } catch {
      // Give a field-specific message without echoing any input.
    }
    if (
      parsed &&
      typeof parsed === 'object' &&
      Array.isArray(parsed) === (type === 'array')
    )
      return parsed;
  }
  throw new Error(
    `${label} needs a valid ${INPUT_TYPES[type].toLowerCase()} value.`
  );
}

/** "A", "A and B", "A, B and C". */
function listed(labels: readonly string[]): string {
  return labels.length < 2
    ? (labels[0] ?? '')
    : `${labels.slice(0, -1).join(', ')} and ${labels[labels.length - 1]}`;
}

/**
 * Indexes of the schema's required fields that have no value yet, in form
 * order, so every one of them can be marked and named at once.
 */
export function missingRequired(
  values: readonly SampleValue[],
  schema: SampleSchema | null = null
): number[] {
  return (schema?.fields ?? []).flatMap((field, i) =>
    field.required && !(values[i]?.value ?? '').trim() ? [i] : []
  );
}

/** The one sentence that names every missing required field. */
export function missingMessage(
  values: readonly SampleValue[],
  schema: SampleSchema | null = null
): string {
  const fields = schema?.fields ?? [];
  const labels = missingRequired(values, schema).map((i) =>
    fieldLabel(fields[i])
  );
  return labels.length ? `Enter a value for ${listed(labels)}.` : '';
}

/** Validate the local draft. Text never goes through JSON.parse or Number. */
export function sampleArguments(
  values: readonly SampleValue[],
  schema: SampleSchema | null = null
): Record<string, unknown> {
  const args: Record<string, unknown> = Object.create(null);
  const fields = schema?.fields ?? [];
  if (schema?.requires_secret)
    throw new Error('This tool needs a secret. Choose another tool to test.');
  // Name every missing required field, not only the first.
  const absent = missingMessage(values, schema);
  if (absent) throw new Error(absent);
  for (const [i, row] of values.entries()) {
    const field = fields[i];
    const key = field?.name ?? row.name.trim();
    const label = field ? fieldLabel(field) : key;
    if (!key && row.value === '') continue;
    if (!key) throw new Error('Name each sample value.');
    if (sensitive.test(key))
      throw new Error('Leave out passwords, tokens and other secrets.');
    if (row.value === '' || (!row.value.trim() && field?.required)) {
      if (field && !field.required) continue;
      throw new Error(`Enter a value for ${label}.`);
    }
    if (
      Object.prototype.hasOwnProperty.call(args, key) ||
      (!field && fields.some((f) => f.name === key))
    )
      throw new Error('Use each argument name only once.');
    if (field?.types.length && !field.types.includes(row.type))
      throw new Error(`Choose a valid type for ${label}.`);
    if (row.type === 'null' && row.value === 'null') {
      args[key] = null;
      continue;
    }
    if (
      (field?.minor_units || /(_minor(_units?)?|_cents|_pence)$/i.test(key)) &&
      !/^-?\d+$/.test(row.value)
    )
      throw new Error(
        `${label} needs whole minor units, such as 24000 for GBP 240.`
      );
    if (
      currency(key) &&
      (!/^[a-z]{3}$/i.test(row.value) ||
        (currencies && !currencies.includes(row.value.toUpperCase())))
    )
      throw new Error('Enter a three-letter currency code, such as GBP.');
    args[key] = parse(row.type, row.value, label);
  }
  const missing = fields.filter(
    (field) => field.required && !(field.name in args)
  );
  if (missing.length)
    throw new Error(`Enter a value for ${listed(missing.map(fieldLabel))}.`);
  if (includesSecret(args))
    throw new Error('Leave out passwords, tokens and other secrets.');
  return args;
}
