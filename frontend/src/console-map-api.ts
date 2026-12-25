/**
 * Home > Map reads. One projection feeds the graph and its table, so both
 * show the same ids, totals, gaps and revision. Reads are cached by scope and
 * filters, then refreshed; the node read is never cached because it carries
 * permission-sensitive request facts.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type { ConsoleReadCache } from './console-read-cache';
import { getAgentKindPresentation } from './utils/agent-kinds';

export type MapKind =
  | 'person'
  | 'device'
  | 'expected'
  | 'agent'
  | 'discovered'
  | 'rule'
  | 'server'
  | 'model'
  | 'flow';
export type MapLane =
  'people_devices' | 'agents' | 'rules' | 'tools_models' | 'work';
export type MapEvidence = 'configured' | 'effective' | 'observed';
export type MapSignIn = 'own' | 'shared' | 'unknown';
export type MapWindow = '24h' | '7d' | '30d' | '1y';

export interface MapNode {
  id: string;
  kind: MapKind;
  lane: MapLane;
  name: string;
  state: string;
  detail: string;
  sign_in?: MapSignIn | null;
  href?: string | null;
  name_is_default?: boolean | null;
}

export interface MapEdge {
  source: string;
  target: string;
  relationship: string;
  evidence: MapEvidence;
  sign_in: MapSignIn;
}

export interface MapKindPage {
  kind: MapKind;
  total: number;
  exact: boolean;
  nodes: MapNode[];
  next_cursor: string | null;
}

export interface MapLaneData {
  lane: MapLane;
  can_add: boolean;
  kinds: MapKindPage[];
}

export interface MapGaps {
  unknown: number;
  discovered: number;
  uncovered: number;
  expected: number | null;
  reporting_at: string | null;
}

export interface ConsoleMap {
  scope: string;
  revision: string;
  window: MapWindow;
  lanes: MapLaneData[];
  edges: MapEdge[];
  gaps: MapGaps;
  home_default_available: boolean;
}

export interface HeldRequest {
  id: string;
  asked_by: string;
  tool: string;
  server: string | null;
  arguments: Record<string, unknown>;
  rule: string | null;
  compared: unknown;
  deadline: string | null;
  href: string;
}

export interface MapCase {
  id: string;
  title: string;
  status: string;
  href: string;
}

export interface MapNodeDetails {
  revision: string;
  node: MapNode;
  neighbour_count: number;
  neighbours: MapNode[];
  relations: MapEdge[];
  next_cursor: string | null;
  held: HeldRequest[];
  cases: MapCase[];
}

/** Filters that live in the URL and key the cache. */
export interface MapFilters {
  kind: MapKind | '';
  evidence: MapEvidence | '';
  person: string;
  window: MapWindow;
  idle: boolean;
}

export const DEFAULT_FILTERS: MapFilters = {
  kind: '',
  evidence: '',
  person: '',
  window: '30d',
  idle: true,
};

export const LANE_TITLES: Record<MapLane, string> = {
  people_devices: 'People and devices',
  agents: 'Agents',
  rules: 'Rules',
  tools_models: 'Tools and models',
  work: 'Work',
};

export const KIND_TITLES: Record<MapKind, string> = {
  person: 'People',
  device: 'Devices',
  expected: 'Devices',
  agent: 'Agents',
  discovered: 'Agents',
  rule: 'Rules',
  server: 'Tools',
  model: 'Models',
  flow: 'Flows',
};

export const EVIDENCE_WORDS: Record<MapEvidence, string> = {
  configured: 'Configured',
  effective: 'Effective',
  observed: 'Observed',
};

export const SIGN_IN_WORDS: Record<MapSignIn, string> = {
  own: 'Own sign-in',
  shared: 'Shared connection',
  unknown: 'Cannot tell yet',
};

/** Only translate known kinds. The same field can contain a literal hostname. */
export function mapAgentKind(value: string): string {
  if (value === 'mcp_config') return 'MCP configuration';
  return getAgentKindPresentation(value)?.label ?? value;
}

export function mapName(node: MapNode): string {
  const { kind, name } = node;
  if (
    node.name_is_default !== true ||
    (kind !== 'agent' && kind !== 'discovered')
  )
    return name;
  // A default ending in "on <hostname>" must keep the literal host.
  if (name.endsWith(' on mcp_config')) return name;
  if (name === 'mcp_config' || name.endsWith(' mcp_config'))
    return name.replace(/mcp_config$/, mapAgentKind('mcp_config'));
  return kind === 'discovered' && name.includes('_')
    ? mapAgentKind(name)
    : name;
}

/** The connection words of a table row: sign-in in words, then the detail. */
export function connectionWords(node: MapNode): string {
  const parts: string[] = [];
  if (node.sign_in && node.sign_in !== 'unknown')
    parts.push(SIGN_IN_WORDS[node.sign_in]);
  const detail =
    node.kind === 'agent' ? mapAgentKind(node.detail) : node.detail;
  if (detail && !parts.includes(detail)) parts.push(detail);
  return parts.join(' · ');
}

/** Impersonation is part of the local cache key, never the API scope. */
export function mapScope(cache?: ConsoleReadCache): string {
  return cache?.scope.scope.replace(/:as$/, '') ?? '';
}

export class MapReadError extends Error {
  constructor(readonly status: number) {
    super(`Map read failed (${status})`);
  }
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/console${path}`, {
    cache: 'no-store',
    signal,
  });
  if (!response.ok) throw new MapReadError(response.status);
  return (await response.json()) as T;
}

/** Query string for the server, in a stable order. */
export function mapQuery(
  filters: MapFilters,
  scope: string,
  extra: Record<string, string> = {}
): string {
  const params = new URLSearchParams();
  if (scope) params.set('scope', scope);
  params.set('window', filters.window);
  if (filters.evidence) params.set('evidence', filters.evidence);
  if (filters.kind) params.set('kind', filters.kind);
  if (filters.person) params.set('person', filters.person);
  if (!filters.idle) params.set('include_idle', 'false');
  for (const [key, value] of Object.entries(extra)) params.set(key, value);
  return params.toString();
}

export async function fetchMap(
  filters: MapFilters,
  scope: string,
  signal?: AbortSignal
): Promise<ConsoleMap> {
  const map = await get<ConsoleMap>(`/map?${mapQuery(filters, scope)}`, signal);
  if (scope && map.scope !== scope) throw new MapReadError(403);
  return map;
}

/**
 * Cached then refreshed. The hit paints at once; the refresh replaces it
 * at its own revision.
 */
export function readMap(
  cache: ConsoleReadCache | undefined,
  filters: MapFilters,
  signal?: AbortSignal
): { hit?: ConsoleMap; savedAt?: number; refresh: Promise<ConsoleMap> } {
  const scope = mapScope(cache);
  if (!cache || cache.disposed)
    return { refresh: fetchMap(filters, scope, signal) };
  const { hit, refresh } = cache.read<ConsoleMap>(
    { resource: 'console.map', filters: { ...filters } },
    (inner) => fetchMap(filters, scope, inner),
    signal
  );
  return { hit: hit?.value, savedAt: hit?.savedAt, refresh };
}

export function fetchKindPage(
  kind: MapKind,
  cursor: string,
  filters: MapFilters,
  scope: string,
  signal?: AbortSignal
): Promise<MapKindPage> {
  return get(
    `/map/kinds/${kind}?${mapQuery({ ...filters, kind: '' }, scope, { cursor })}`,
    signal
  );
}

export function fetchEdges(
  ids: string[],
  filters: MapFilters,
  scope: string,
  signal?: AbortSignal
): Promise<MapEdge[]> {
  const query = new URLSearchParams(mapQuery(filters, scope));
  for (const id of ids) query.append('ids', id);
  return get(`/map/edges?${query}`, signal);
}

export function fetchNode(
  id: string,
  scope: string,
  options: { kind?: MapKind | ''; cursor?: string; window?: MapWindow } = {},
  signal?: AbortSignal
): Promise<MapNodeDetails> {
  const params = new URLSearchParams();
  if (scope) params.set('scope', scope);
  if (options.kind) params.set('neighbour_kind', options.kind);
  if (options.cursor) params.set('cursor', options.cursor);
  if (options.window) params.set('window', options.window);
  return get(`/map/nodes/${encodeURIComponent(id)}?${params}`, signal);
}

/** Read the URL into filters, ignoring values the page does not offer. */
export function filtersFromUrl(search: string): MapFilters {
  const params = new URLSearchParams(search);
  const kinds = Object.keys(KIND_TITLES);
  const kind = params.get('kind') ?? '';
  const evidence = params.get('evidence') ?? '';
  const window = params.get('window') ?? '';
  const person = params.get('person') ?? '';
  return {
    kind: (kinds.includes(kind) ? kind : '') as MapKind | '',
    evidence: (evidence in EVIDENCE_WORDS ? evidence : '') as MapEvidence | '',
    person: /^[0-9a-f-]{36}$/iu.test(person) ? person : '',
    window: (['24h', '7d', '30d', '1y'].includes(window)
      ? window
      : '30d') as MapWindow,
    idle: params.get('idle') !== '0',
  };
}

/** Write filters, view and selection back without dropping other params. */
export function urlWith(
  search: string,
  changes: Partial<MapFilters> & { view?: 'map' | 'table' | ''; node?: string }
): string {
  const params = new URLSearchParams(search);
  const set = (key: string, value: string, fallback = ''): void => {
    if (value && value !== fallback) params.set(key, value);
    else params.delete(key);
  };
  if ('kind' in changes) set('kind', changes.kind ?? '');
  if ('evidence' in changes) set('evidence', changes.evidence ?? '');
  if ('person' in changes) set('person', changes.person ?? '');
  if ('window' in changes) set('window', changes.window ?? '', '30d');
  if ('idle' in changes) set('idle', changes.idle === false ? '0' : '');
  if ('view' in changes) set('view', changes.view ?? '');
  if ('node' in changes) set('node', changes.node ?? '');
  const text = params.toString();
  return text ? `?${text}` : '';
}

/** Every node of a map, in lane and slot order. */
export function allNodes(map: ConsoleMap | undefined): MapNode[] {
  return (
    map?.lanes.flatMap((lane) => lane.kinds.flatMap((kind) => kind.nodes)) ?? []
  );
}
