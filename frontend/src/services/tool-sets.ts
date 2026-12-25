import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';

export interface SetMember {
  mcp_server_id: string | null;
  tool_name: string | null;
}

export interface SetRule extends SetMember {
  preset?: 'code_writes' | 'code_no_delete' | 'treat_as_read' | null;
  decision: 'allow' | 'deny' | 'require_approval';
}

export interface Caller {
  kind: 'users' | 'teams' | 'agents' | 'keys' | 'clients';
  id: string;
  user_id: string | null;
  name: string;
  tool_set_id: string | null;
}

export function bindingPath(caller: Caller): string {
  const id = encodeURIComponent(caller.id);
  if (caller.kind === 'keys') return '/keys/' + id;
  if (caller.kind === 'clients') return '/clients/' + caller.user_id + '/' + id;
  return '/principals/' + caller.kind + '/' + id;
}

export interface SetInput {
  name: string;
  slug: string;
  description: string;
  enabled: boolean;
  include_builtins: boolean;
  members: SetMember[];
  read_only?: boolean;
  approve_changes?: boolean;
  rules?: SetRule[];
}

export interface ToolSet extends SetInput {
  id: string;
  bound_callers: string[];
  /** One agent's own selection; nobody else can use it. */
  private?: boolean;
}

export class ToolSetRequestError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

export function toolSetRequest<T>(): Promise<T>;
export function toolSetRequest<T = void>(
  path: string,
  method: string,
  body?: unknown,
  cache?: RequestCache
): Promise<T>;
export async function toolSetRequest(
  path = '',
  method = 'GET',
  body?: unknown,
  cache?: RequestCache
): Promise<unknown> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/tool-sets' + path, {
    method,
    cache,
    headers:
      body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw new ToolSetRequestError(
      typeof detail === 'string' ? detail : 'Could not update tool sets.',
      response.status
    );
  }
  return response.status === 204 ? undefined : response.json();
}

export interface MemberAccess {
  can_manage: boolean;
  assignments: {
    source: 'member' | 'team';
    name: string;
    label: string;
    slug: string;
    enabled: boolean;
  }[];
}

/** Only an explicitly empty assignment list permits the account URL. */
export function assignmentBlocker(access: MemberAccess | null): string {
  if (
    typeof access?.can_manage !== 'boolean' ||
    !Array.isArray(access.assignments) ||
    access.assignments.some(
      (set) =>
        !set?.name ||
        typeof set.enabled !== 'boolean' ||
        typeof set.slug !== 'string' ||
        !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(set.slug) ||
        (set.source !== 'member' && set.source !== 'team')
    )
  )
    return 'Could not verify your assigned tool sets.';
  if (access.assignments.some((set) => !set.enabled))
    return 'An assigned tool set is disabled. Ask an account admin to review your access.';
  return '';
}
