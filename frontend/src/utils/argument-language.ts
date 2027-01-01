import type { ApprovalRuleContext } from '../types';

export type Inspection =
  | ApprovalRuleContext['code_inspection']
  | ApprovalRuleContext['sql_inspection'];

export function argumentInspection(
  context?: ApprovalRuleContext | null
): Inspection {
  if (context?.reference_only || context?.tool_args_redacted) return undefined;
  return context?.sql_inspection ?? context?.code_inspection;
}

export const languages = {
  javascript: 'JavaScript',
  typescript: 'TypeScript',
  sql: 'SQL',
  json: 'JSON',
  bash: 'Shell',
  yaml: 'YAML',
  text: 'Plain text',
};
export type Language = keyof typeof languages;

/** Prefer the inspected field. A name like "query" alone can also mean prose. */
export function argumentLanguage(
  text: string,
  field = '',
  inspection?: Inspection
): Language {
  if (inspection?.argument === field && inspection.language) {
    const name = inspection.language.toLowerCase();
    if (name === 'shell' || name === 'sh') return 'bash';
    if (Object.prototype.hasOwnProperty.call(languages, name))
      return name as Language;
  }
  const start = text.trimStart().slice(0, 4096);
  if (/^[{[]/.test(start)) {
    try {
      JSON.parse(text);
      return 'json';
    } catch {
      /* Could be a program. */
    }
  }
  if (
    /^(?:select\s+(?:[\d*'"]|[\s\S]+?\bfrom\s)|with\s+\w+\s+as\s*\(|insert\s+into\s|update\s+\S+\s+set\s|delete\s+from\s|(?:create|drop|alter)\s+(?:table|view|index)\s)/i.test(
      start
    )
  )
    return 'sql';
  if (
    /^#!.*\b(?:ba|z|k)?sh\b/.test(start) ||
    (/^(?:command|cmd|shell)$/.test(field) &&
      /^(?:[\w./-]+)(?:\s|$)/.test(start))
  )
    return 'bash';
  if (/^(?:---\s*\n)?[\w-]+:(?= |\n)[\s\S]*\n\s*(?:[\w-]+:|-[ \t])/.test(start))
    return 'yaml';
  if (
    /^(?:export\s+)?(?:interface\s+\w+\s*\{|type\s+\w+\s*=|(?:const|let)\s+\w+\s*:)/m.test(
      start
    )
  )
    return 'typescript';
  if (
    /^\s*(?:export\s+(?:default\s+)?)?(?:(?:const|let|var)\s+[\w$]+\s*=|(?:async\s+)?(?:function\b|\([^)]*\)\s*=>)|(?:await\s+)?(?:fetch|\w+\.\w+)\s*\(|new Blob\s*\(|import\s+.+\s+from\s+['"])/m.test(
      start
    )
  )
    return 'javascript';
  return 'text';
}

/** Only prose fields can become Markdown, even when code contains markup. */
export function proseArgument(field: string, value: unknown): boolean {
  if (
    typeof value !== 'string' ||
    !value.trim() ||
    /^(?:\*{3,}|\[?(?:redacted|masked|withheld)\]?|hidden, open in Preloop)$/i.test(
      value.trim()
    )
  )
    return false;
  const name = field.replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase();
  if (
    /(^|[_-])(code|sql|query|script|cmd|command|shell|json|source|diff|patch)([_-]|$)/.test(
      name
    )
  )
    return false;
  if (
    !/(^|[_-])(markdown|md|message|body|description|comment|note|text|reply|content|summary|instructions?|reason|intent)([_-]|$)/.test(
      name
    )
  )
    return false;
  if (
    !/[\n\r]/.test(value) &&
    !/(^|[_-])(markdown|md)$/.test(name) &&
    !/(?:[*`]|~~|(?:^|\s)_[^_]+_|\[.+?\][([:]|<\S|^#{1,6} |^[-+>] )/.test(value)
  )
    return false;
  if (
    /^\s*(?:#!|(?:def|class|from|import|return|echo|curl|sudo|git|npm|python\d*)\s|\w+\s*=)/.test(
      value
    )
  )
    return false;
  return argumentLanguage(value, field) === 'text';
}

/** A one-line summary cannot substitute for the formatted argument. */
export function needsArgumentReader(args: Record<string, unknown>): boolean {
  return Object.entries(args ?? {}).some(
    ([name, value]) =>
      (name === 'intent' && typeof value === 'string') ||
      proseArgument(name, value)
  );
}
