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
