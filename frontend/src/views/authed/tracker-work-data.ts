import { ApiError, fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { ConsolePager, type CursorPage } from '../../console-paging';
import { type ConsoleReadCache } from '../../console-read-cache';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';

export const root = '/console/flows/trackers';
export const providers: Record<string, string> = {
  github: 'GitHub',
  gitlab: 'GitLab',
  azure_devops: 'Azure DevOps',
  bitbucket: 'Bitbucket Cloud',
  bitbucket_dc: 'Bitbucket Data Center',
  jira: 'Jira',
};
export type WorkPage =
  'trackers' | 'tracker' | 'issue' | 'similar' | 'compliance' | 'dependencies';
export interface Reference {
  id: string;
  name: string;
  status?: string;
  created_at?: string;
}
export interface WorkItem {
  id: string;
  name: string;
  state: string;
  host?: string;
  created_at?: string;
  authorization_state?: string;
  tracker_id: string;
  tracker_type: string;
  tracker: string;
  projects: number;
  organization?: string;
  group?: string;
  scope?: Record<string, number>;
  example?: string;
  auth_type: string;
  oauth_installation_id?: string;
  last_validation?: string;
  token_expires_at?: string;
  token_expiry_status?: string;
  is_valid?: boolean;
  checked_at?: string;
  synced?: string;
  event?: string;
  delivered_at?: string;
  subscription?: string;
  identifier?: string;
  project: string;
  project_id: string;
  open_issues?: number;
  issue_id: string;
  title: string;
  description?: string;
  status: string;
  key: string;
  updated_at: string;
  other_id?: string;
  other_title?: string;
  other_key?: string;
  other_updated_at?: string;
  score?: number;
  decision?: string;
  pair_id?: string | null;
  resolution?: string;
  reason?: string;
  suggestion?: string;
  confirmed?: boolean;
  external_url?: string;
  labels?: string[];
  flows?: Reference[];
  cases?: Reference[];
  parent?: { id: string; key: string };
  number?: number;
  author?: string;
  draft?: boolean;
  source_branch?: string;
  target_branch?: string;
}

export function can(permission: string): boolean {
  const session = currentConsoleSession();
  return !!session?.enabled && hasPermission(session.permissions, permission);
}

export function safeSubject(raw?: string): string | undefined {
  if (!raw) return;
  try {
    const url = new URL(raw);
    if (
      ['https:', 'http:'].includes(url.protocol) &&
      !url.username &&
      !url.password
    )
      return url.href;
  } catch {
    return;
  }
}

export async function workRequest<T>(
  path: string,
  signal?: AbortSignal,
  body?: unknown,
  method = 'POST'
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal,
    cache: 'no-store',
    passive: body === undefined,
    ...(body !== undefined
      ? {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok)
    throw new ApiError(
      'Could not confirm the update. Refresh.',
      response.status
    );
  return response.json();
}

export function inventory(
  cache: ConsoleReadCache,
  resource: 'trackers' | 'issues',
  filters: Record<string, string>,
  changed: () => void
): ConsolePager<WorkItem> {
  const path = '/work/' + resource + '?' + new URLSearchParams(filters);
  return new ConsolePager<WorkItem>(
    cache,
    { resource: 'work.' + resource, filters },
    {
      page: (cursor, limit, signal) =>
        workRequest(
          path + '&limit=' + limit + '&cursor=' + (cursor ?? 0),
          signal
        ),
      count: (signal) => workRequest(path + '&count=true', signal),
    },
    changed
  );
}

export function readDetail(
  cache: ConsoleReadCache,
  tracker: string,
  issue: string,
  signal?: AbortSignal
) {
  return cache.read<WorkItem>(
    { resource: 'work.detail', filters: { tracker, issue } },
    async (abort) => {
      if (issue)
        return workRequest(
          '/work/trackers/' +
            encodeURIComponent(tracker) +
            '/issues/' +
            encodeURIComponent(issue),
          abort
        );
      const page = await workRequest<CursorPage<WorkItem>>(
        '/work/trackers?tracker_id=' + encodeURIComponent(tracker),
        abort
      );
      if (!page.items[0]) throw new ApiError('Tracker unavailable.', 404);
      return page.items[0];
    },
    signal
  );
}

export function invalidateWork(cache: ConsoleReadCache): void {
  cache.invalidate(
    'work.detail',
    'work.trackers',
    'work.trackers.count',
    'work.issues',
    'work.issues.count',
    'work.pulls',
    'home'
  );
}

export function issueHref(row: WorkItem, other = false): string {
  return (
    root +
    '/' +
    row.tracker_id +
    '/issues/' +
    (other ? row.other_id : row.issue_id || row.id)
  );
}

export function issuePath(kind: string, projects: string): string {
  return (
    root +
    '/issues' +
    (kind === 'similar' ? '' : '/' + kind) +
    (projects ? '?projects=' + encodeURIComponent(projects) : '')
  );
}

export function callerPath(value: string | null): string {
  if (!value?.startsWith('/console/')) return '';
  const url = new URL(value, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith('/console/'))
    return '';
  const keep = new Set([
    'tab',
    'project',
    'projects',
    'step',
    'preset',
    'flowId',
    'caseId',
    'trackerId',
    'draft',
    'status',
    'source',
  ]);
  if (
    url.pathname === '/console/flows/new' &&
    url.searchParams.get('setup') === 'reviews'
  ) {
    url.searchParams.set('setup', 'reviews');
    keep.add('setup');
  }
  for (const key of [...url.searchParams.keys()])
    if (!keep.has(key)) url.searchParams.delete(key);
  return (
    url.pathname +
    url.search +
    (/^#[a-zA-Z0-9_-]+$/.test(url.hash) ? url.hash : '')
  );
}

/** Preview the signed-in member's saved tool rules using the draft target.
 * Provider privileges and a future flow's own identity are separate checks.
 */
export async function previewRule(
  tool: string,
  label: string,
  args: Record<string, unknown>
): Promise<string> {
  const subject = currentConsoleSession()?.cache.scope.effectivePerson;
  const unknown = label + ' · Cannot tell yet';
  if (!subject || !can('view_policies')) return unknown;
  try {
    const result = await workRequest<
      import('../../components/effective-access-preview').EffectiveAccess
    >('/effective-access/preview', undefined, {
      subject: { kind: 'member', id: subject },
      tool_id: 'builtin/' + tool,
      arguments: args,
    });
    const outcome = {
      allowed: 'Allowed',
      approval_required: 'Approval required',
      blocked: 'Refused',
      indeterminate: 'Cannot tell yet',
    }[result.outcome];
    if (!outcome) return unknown;
    return [
      label,
      outcome,
      result.credential?.upstream?.auth_type !== 'none'
        ? result.credential?.upstream?.auth_type
        : undefined,
      result.controlling?.label,
      result.controlling?.detail,
      result.approval_route?.workflow_name,
    ]
      .filter(Boolean)
      .join(' · ');
  } catch {
    return unknown;
  }
}
