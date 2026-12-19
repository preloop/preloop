import type {
  SavedSessionView,
  SessionRow,
  SessionViewFilters,
} from '../../session-reader-api';
import {
  AGENT_KIND_PRESENTATION,
  agentKindLabel,
} from '../../utils/agent-kinds';
import { takeSessionSearch } from '../../utils/session-search-context';

export interface Criteria {
  query: string;
  filters: SessionViewFilters;
}

export const sortLabels = {
  live: 'Live first',
  last_activity: 'Last activity',
  started: 'Start time',
  cost: 'Cost',
  requests: 'Requests',
};
export const stateLabels = { live: 'Live', idle: 'Idle', ended: 'Ended' };
export const artifactLabels = {
  any: 'Any artifact',
  transcript: 'Transcript',
  screenshot: 'Screenshot',
  document: 'Document',
  audio: 'Audio',
  recording: 'Recording',
  screencast: 'Screencast',
  generated_file: 'Generated file',
  trace: 'Trace',
};
export const ranges: Record<number, string> = {
  1440: 'Last 24 hours',
  10080: 'Last 7 days',
  43200: 'Last 30 days',
  129600: 'Last 90 days',
  525600: 'Last year',
};

export function dayBoundary(value: string, end = false): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return;
  const date = new Date(value + 'T00:00:00');
  if (!Number.isFinite(date.getTime())) return;
  if (end) date.setDate(date.getDate() + 1);
  return date.toISOString();
}

export function localDay(iso?: string | null, end = false): string {
  if (!iso) return '';
  const date = new Date(Date.parse(iso) - (end ? 1 : 0));
  if (!Number.isFinite(date.getTime())) return '';
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);
}

export function viewCriteria(view: SavedSessionView): Criteria {
  return { query: view.query, filters: view.filters as SessionViewFilters };
}

export function readCriteria(search: string): Criteria {
  const params = new URLSearchParams(search);
  const filters: SessionViewFilters = { version: 2 };
  if (
    params.get('view') === 'continue' ||
    params.get('can_continue') === 'true'
  )
    filters.can_continue = true;
  const state = params.get('state') || params.get('status');
  if (state === 'active') filters.state = 'live';
  if (state === 'live' || state === 'idle' || state === 'ended')
    filters.state = state;
  const sort = params.get('sort');
  if (sort && Object.prototype.hasOwnProperty.call(sortLabels, sort))
    filters.sort = sort as SessionViewFilters['sort'];
  const source = params.get('source_type');
  if (source && source !== 'all') {
    if (Object.prototype.hasOwnProperty.call(AGENT_KIND_PRESENTATION, source))
      filters.agent_kind = source;
    else filters.source = source;
  }
  for (const key of [
    'agent_id',
    'agent_kind',
    'workspace_id',
    'source',
    'has_artifacts',
  ] as const) {
    const value = params.get(key);
    if (value && value !== 'all') filters[key] = value;
  }
  if (params.has('agent')) filters.agent_id = params.get('agent');
  // The agent page's All sessions link names the agent as `agentId`.
  if (params.get('agentId')) filters.agent_id = params.get('agentId');
  const range = params.get('range');
  const minutes = Number(params.get('relative_minutes'));
  if (range && /^last-(7|30|90)$/.test(range))
    filters.relative_minutes = Number(range.slice(5)) * 1440;
  else if (Number.isSafeInteger(minutes) && minutes > 0 && minutes <= 5256000)
    filters.relative_minutes = minutes;
  else {
    const start = params.get('start_date'),
      end = params.get('end_date');
    filters.start_date = localDay(start)
      ? start
      : dayBoundary(params.get('from') || '');
    filters.end_date = localDay(end)
      ? end
      : dayBoundary(params.get('to') || '', true);
  }
  return {
    query: params.get('q') ?? takeSessionSearch(params.get('searchRef')) ?? '',
    filters,
  };
}

/** Strip API defaults so a reopened view can compare equal to its draft. */
export function criteriaKey({ query, filters }: Criteria): string {
  return JSON.stringify([
    query.trim(),
    Object.entries(filters)
      .filter(
        ([key, value]) =>
          value && key !== 'version' && !(key === 'sort' && value === 'live')
      )
      .sort(),
  ]);
}

export function criteriaLink(criteria: Criteria, includeWords = false): string {
  const url = new URL('/console/sessions', location.origin);
  for (const [key, value] of Object.entries(criteria.filters)) {
    if (key !== 'version' && value && !(key === 'sort' && value === 'live'))
      url.searchParams.set(key, String(value));
  }
  if (includeWords && criteria.query.trim())
    url.searchParams.set('q', criteria.query.trim());
  return url.href;
}

export function chips(
  f: SessionViewFilters,
  rows: readonly SessionRow[] = []
): [keyof SessionViewFilters, string][] {
  const values: [keyof SessionViewFilters, string][] = [];
  if (f.state) values.push(['state', stateLabels[f.state]]);
  if (f.can_continue) values.push(['can_continue', 'Can continue']);
  if (f.agent_id)
    values.push([
      'agent_id',
      'Agent · ' +
        (rows.find((r) => r.agent_id === f.agent_id)?.agent_name || f.agent_id),
    ]);
  if (f.agent_kind)
    values.push(['agent_kind', 'Kind · ' + agentKindLabel(f.agent_kind)]);
  if (f.source)
    values.push(['source', 'Source · ' + f.source.replace(/_/g, ' ')]);
  if (f.workspace_id)
    values.push(['workspace_id', 'Workspace · ' + f.workspace_id]);
  if (f.has_artifacts)
    values.push([
      'has_artifacts',
      artifactLabels[f.has_artifacts as keyof typeof artifactLabels] ||
        f.has_artifacts,
    ]);
  if (f.relative_minutes)
    values.push([
      'relative_minutes',
      ranges[f.relative_minutes] ?? 'Last ' + f.relative_minutes + ' minutes',
    ]);
  if (f.start_date)
    values.push(['start_date', 'From ' + localDay(f.start_date)]);
  if (f.end_date)
    values.push(['end_date', 'Through ' + localDay(f.end_date, true)]);
  if (f.sort && f.sort !== 'live')
    values.push(['sort', 'Sort · ' + sortLabels[f.sort]]);
  return values;
}
