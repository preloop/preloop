import { parse } from 'yaml';

const help: Record<string, string> = {
  version: 'Selects the file format Preloop reads.',
  metadata: 'Names the policy and describes this export.',
  mcp_servers: 'Connects Preloop to the servers that provide tools.',
  approval_routes: 'Sets who reviews a request and how long they can respond.',
  approval_workflows:
    'Sets who reviews a request and how long they can respond.',
  tools: 'Sets which tool calls are allowed, blocked or sent for approval.',
  model_io: 'Checks messages sent to models and the replies they return.',
  sensitive_data:
    'Defines which sensitive values to detect and how to handle them.',
  tool_sets: 'Groups tools and limits which callers can use them.',
  resource_shares: 'Shares selected resources with other accounts.',
  access_rules: 'Sets who can perform actions on account resources.',
  access_rule_mode:
    'Sets whether Preloop reports or enforces each access check.',
  resource_access: 'Sets access to individual resources.',
  defaults: 'Sets what happens when no more specific rule applies.',
};

export interface Section {
  name: string;
  description?: string;
  count: string;
  children: Row[];
}
export type Row = Section | number;

function count(n: number, noun: string): string {
  return n.toLocaleString() + ' ' + noun + (n === 1 ? '' : 's');
}

function label(value: string): string {
  if (/^['"]/.test(value)) {
    try {
      return String(parse(value));
    } catch {
      // A wrapped scalar still has its full text in the numbered lines.
    }
  }
  return value;
}

/** Index the block layout emitted by export_policy_to_yaml. Only the current
 * masked export reaches this view. Drafts and uploads use the policy editor.
 * Keep original line offsets even for tools interleaved across servers. */
export function policyOutline(
  text: string,
  ids: string[][]
): {
  lines: string[];
  roots: Row[];
  sections: Section[];
  links: Map<number, string>;
} {
  const lines = text.split(/\r?\n/);
  if (!lines[lines.length - 1]) lines.pop();
  const roots: Row[] = [];
  const sections: Section[] = [];
  const links = new Map<number, string>();
  const servers = new Map<string, Section>();
  let section: Section | undefined;
  let toolIndex = 0;
  let ruleCount = 0;
  function add(parent: Row[], name: string, description?: string): Section {
    const node: Section = { name, description, count: '', children: [] };
    parent.push(node);
    sections.push(node);
    return node;
  }
  for (let i = 0; i < lines.length; i++) {
    const key = /^([a-z_]+):(?: |$)/.exec(lines[i])?.[1];
    if (key)
      section = add(
        roots,
        key,
        help[key] || 'Contains additional settings for this policy.'
      );
    if (!section) {
      roots.push(i);
      continue;
    }
    const start = /^- name: (.+)/.exec(lines[i]);
    if (start && (section.name === 'tools' || section.name === 'mcp_servers')) {
      const first = i;
      let server = '';
      let inConditions = false;
      const conditions: number[] = [];
      while (i + 1 < lines.length && /^( |$)/.test(lines[i + 1])) {
        const line = lines[++i];
        if (line.startsWith('  source: ')) server = label(line.slice(10));
        if (/^  [^ -]/.test(line)) inConditions = line === '  conditions:';
        if (inConditions && line.startsWith('  - ')) conditions.push(i);
      }
      let parent = section;
      if (section.name === 'tools') {
        server ||= 'Unspecified server';
        parent = servers.get(server) ?? add(section.children, server);
        servers.set(server, parent);
        const rules = ids[toolIndex++];
        if (rules?.length === conditions.length) {
          conditions.forEach((line, j) => {
            if (rules[j]) links.set(line, rules[j]);
          });
        }
        ruleCount += conditions.length;
      }
      const node = add(parent.children, label(start[1]));
      for (let j = first; j <= i; j++) node.children.push(j);
      node.count =
        section.name === 'tools'
          ? count(conditions.length, 'rule')
          : count(node.children.length, 'line');
      parent.count = count(parent.children.length, 'tool');
    } else section.children.push(i);
  }
  for (const root of roots) {
    if (typeof root === 'number') continue;
    if (root.name === 'tools')
      root.count = count(toolIndex, 'tool') + ' · ' + count(ruleCount, 'rule');
    else if (root.name === 'mcp_servers')
      root.count = count(
        root.children.filter((r) => typeof r !== 'number').length,
        'server'
      );
    else root.count = count(root.children.length, 'line');
  }
  return { lines, roots, sections, links };
}
