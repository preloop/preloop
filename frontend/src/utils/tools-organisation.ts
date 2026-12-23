import { toolLabel } from '../utils/tool-label';
/**
 * Ordering, counting and search ranking for the Tools page.
 *
 * Kept free of Lit so the rules the page follows (what "enabled" means,
 * which tool comes first, which match ranks higher) are tested in one place
 * and the summary strip and server headers cannot drift apart again.
 */

import type { McpDefault } from '../types';

export type ToolSort = 'rules' | 'name' | 'used';

export const TOOL_SORTS: ReadonlyArray<{ value: ToolSort; label: string }> = [
  { value: 'rules', label: 'Rules first' },
  { value: 'name', label: 'Name' },
  { value: 'used', label: 'Most used' },
];

export function isToolSort(
  value: string | null | undefined
): value is ToolSort {
  return value === 'rules' || value === 'name' || value === 'used';
}

/** The fields of a tool these helpers read. */
export interface OrganisedTool {
  name: string;
  description?: string | null;
  is_enabled: boolean;
  is_supported?: boolean;
  approval_workflow_id?: string | null;
  has_approval_condition?: boolean;
  access_rules?: Array<{ is_enabled?: boolean }>;
}

export function toolRowKey(tool: {
  name: string;
  source: string;
  source_id?: string | null;
  missing_tool?: boolean;
  config_id?: string | null;
}): string {
  if (tool.missing_tool && tool.config_id) return `retired:${tool.config_id}`;
  return `${tool.name}-${tool.source}-${tool.source_id || 'none'}`;
}

export function toolIsAvailable(tool: OrganisedTool): boolean {
  return tool.is_supported !== false;
}

/**
 * One definition of "enabled" for the strip and every server header: a tool
 * this instance cannot serve does not count, whatever its switch says.
 */
export function toolCountsAsEnabled(tool: OrganisedTool): boolean {
  return toolIsAvailable(tool) && tool.is_enabled;
}

/** Only enabled rules count, as on the rows. */
export function toolHasRules(tool: OrganisedTool): boolean {
  return Boolean(
    (tool.access_rules || []).some((rule) => rule.is_enabled !== false) ||
    tool.approval_workflow_id ||
    tool.has_approval_condition
  );
}

/** The account-wide policy before an individual agent or call adds restrictions. */
export function serverAccessText(
  count: number,
  policy: McpDefault | null
): string {
  const countText =
    count === 1
      ? '1 tool enabled. It has no active rule.'
      : `${count} tools enabled. None has an active rule.`;
  return `${countText} ${policy ? mcpDefaultText(policy) : 'The account default could not be confirmed.'}`;
}

export function mcpDefaultText(policy: McpDefault): string {
  return {
    allow: 'The account default allows every call.',
    deny: 'The account default blocks every call.',
    require_approval: 'The account default requires approval.',
    approve_first_use: 'The account requires approval before first use.',
  }[policy];
}

export interface ToolCounts {
  total: number;
  enabled: number;
  unavailable: number;
}

export function countTools(tools: OrganisedTool[]): ToolCounts {
  let enabled = 0;
  let unavailable = 0;
  for (const tool of tools) {
    if (!toolIsAvailable(tool)) unavailable += 1;
    else if (tool.is_enabled) enabled += 1;
  }
  return { total: tools.length, enabled, unavailable };
}

/**
 * Lower is better: 0 name prefix, 1 name substring, 2 server name,
 * 3 description only. `null` is no match. An empty query matches all.
 */
export function searchRank(
  tool: OrganisedTool,
  query: string,
  serverName = ''
): number | null {
  const q = query.trim().toLowerCase();
  if (!q) return 0;
  const name = toolLabel(tool).toLowerCase();
  if (name.startsWith(q)) return 0;
  if (name.includes(q)) return 1;
  if (serverName.toLowerCase().includes(q)) return 2;
  if ((tool.description || '').toLowerCase().includes(q)) return 3;
  return null;
}

/** Rank of a match found only in the description. */
export const DESCRIPTION_ONLY_RANK = 3;

function byName(a: OrganisedTool, b: OrganisedTool): number {
  // Natural order: tool_2 before tool_10.
  return a.name.localeCompare(b.name, undefined, { numeric: true });
}

/**
 * Order the tools inside one server. While searching, better matches come
 * first and the chosen sort breaks ties inside each match rank.
 */
export function sortTools<T extends OrganisedTool>(
  tools: T[],
  sort: ToolSort,
  usage: Record<string, number> = {},
  query = '',
  serverName = ''
): T[] {
  const bucket = (tool: T): number => {
    if (sort === 'rules') {
      if (toolHasRules(tool)) return 0;
      if (toolCountsAsEnabled(tool)) return 1;
      return 2;
    }
    return 0;
  };
  const rank = (tool: T): number =>
    query.trim() ? (searchRank(tool, query, serverName) ?? 9) : 0;
  return [...tools].sort((a, b) => {
    const byRank = rank(a) - rank(b);
    if (byRank) return byRank;
    if (sort === 'used') {
      const diff = (usage[b.name] || 0) - (usage[a.name] || 0);
      if (diff) return diff;
    }
    return bucket(a) - bucket(b) || byName(a, b);
  });
}

export interface HighlightPart {
  text: string;
  match: boolean;
}

/** Split `text` into runs that do and do not match `query` (any case). */
export function highlightParts(text: string, query: string): HighlightPart[] {
  const q = query.trim().toLowerCase();
  if (!q || !text) return [{ text, match: false }];
  const parts: HighlightPart[] = [];
  const lower = text.toLowerCase();
  let at = 0;
  for (;;) {
    const hit = lower.indexOf(q, at);
    if (hit < 0) break;
    if (hit > at) parts.push({ text: text.slice(at, hit), match: false });
    parts.push({ text: text.slice(hit, hit + q.length), match: true });
    at = hit + q.length;
  }
  if (at < text.length) parts.push({ text: text.slice(at), match: false });
  return parts;
}

const PLACEHOLDER_HOST = /[<>{}$]|^your[-_.]|^example\.(com|org|net)$/i;

/**
 * Preloop cannot reach this URL from the server side: a loopback or
 * unspecified address, a placeholder left in an agent's config, or not a
 * URL at all. Private network ranges are never flagged, and loopback is
 * not flagged when `instanceHost` (where this console is served) is itself
 * local: a self-hosted Preloop reaches both.
 */
function isLoopback(host: string): boolean {
  return (
    host === 'localhost' ||
    host.endsWith('.localhost') ||
    host === '::1' ||
    host === '0.0.0.0' ||
    host === '::' ||
    /^127\./.test(host)
  );
}

/** A host only reachable from its own machine or network. */
function isLocalHost(host: string): boolean {
  const h = host.toLowerCase().replace(/^\[|\]$/g, '');
  return (
    isLoopback(h) ||
    !h.includes('.') ||
    /^10\./.test(h) ||
    /^192\.168\./.test(h) ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(h) ||
    h.endsWith('.local') ||
    h.endsWith('.internal')
  );
}

export function isUnreachableServerUrl(
  raw: string | null | undefined,
  instanceHost = ''
): boolean {
  const value = (raw || '').trim();
  if (!value) return true;
  // URL() percent-encodes "<" and "$", so look at the raw host first.
  const rawHost = value.replace(/^[a-z]+:\/\//i, '').split(/[/:?#]/)[0];
  if (PLACEHOLDER_HOST.test(rawHost)) return true;
  let host: string;
  try {
    host = new URL(value).hostname.toLowerCase().replace(/^\[|\]$/g, '');
  } catch {
    return true;
  }
  if (PLACEHOLDER_HOST.test(host)) return true;
  // A Preloop on the same machine or network reaches its loopback; a hosted
  // one reaches only the public internet.
  return isLoopback(host) && !(instanceHost && isLocalHost(instanceHost));
}

export interface ServerOrigin {
  kind: 'own' | 'imported';
  /** Display name of the agent whose import added the server. */
  agent?: string;
  /** Imported and its URL cannot be reached from Preloop. */
  unreachable: boolean;
}

interface OriginServer {
  id: string;
  name: string;
  url?: string;
  created_at?: string;
}

interface OriginAgent {
  display_name: string;
  managed_mcp_servers?: string[];
}

/**
 * Where each server came from. An agent import records the server names it
 * added on the agent (`managed_mcp_servers`); anything else was added here.
 */
export function serverOrigins(
  servers: OriginServer[],
  agents: OriginAgent[],
  instanceHost = ''
): Map<string, ServerOrigin> {
  const importedBy = new Map<string, string>();
  for (const agent of agents) {
    for (const name of agent.managed_mcp_servers || []) {
      if (!importedBy.has(name)) importedBy.set(name, agent.display_name);
    }
  }
  const origins = new Map<string, ServerOrigin>();
  for (const server of servers) {
    const agent = importedBy.get(server.name);
    origins.set(
      server.id,
      agent
        ? {
            kind: 'imported',
            agent,
            unreachable: isUnreachableServerUrl(server.url, instanceHost),
          }
        : { kind: 'own', unreachable: false }
    );
  }
  return origins;
}

/**
 * The user's own servers first (newest first, then by name), then imported
 * ones, reachable before unreachable, each newest first.
 */
export function orderServers<T extends OriginServer>(
  servers: T[],
  origins: Map<string, ServerOrigin>
): T[] {
  const tier = (server: T): number => {
    const origin = origins.get(server.id);
    if (!origin || origin.kind === 'own') return 0;
    return origin.unreachable ? 2 : 1;
  };
  return [...servers].sort(
    (a, b) =>
      tier(a) - tier(b) ||
      (b.created_at || '').localeCompare(a.created_at || '') ||
      a.name.localeCompare(b.name, undefined, { numeric: true })
  );
}

/** Link between the directory and a server while preserving the list filters. */
export function serverLocation(id?: string): string {
  const url = new URL(window.location.href);
  if (id) {
    url.searchParams.set('tab', 'mcp');
    url.searchParams.set('server', id);
  } else {
    url.searchParams.delete('server');
  }
  return url.pathname + url.search;
}
