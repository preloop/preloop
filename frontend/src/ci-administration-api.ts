import { REST_API_PREFIX } from './api-path';
/** Human administration only. Issued secrets have no cache or storage path. */
import { fetchWithAuth, type AuthFetchOptions } from './api';
export const CI_ACTIONS = [
  'flow:trigger',
  'execution:read',
  'execution:result:read',
  'execution:evidence:read',
  'execution:result-export:read',
  'execution:stop',
  'execution:review:publish',
  'subscription:create',
  'subscription:read',
  'subscription:update',
  'subscription:delete',
  'subscription:secret:rotate',
] as const;
export type CiAction = (typeof CI_ACTIONS)[number];
export interface CiGrant {
  version: 1;
  project_id: string;
  flow_id: string;
  actions: CiAction[];
}
export interface CiKey {
  id: string;
  actions: CiAction[];
  is_active: boolean;
  expires_at: string | null;
  created_at: string | null;
  last_used_at: string | null;
}
export interface CiIdentity {
  id: string;
  name: string;
  is_active: boolean;
  /** Permanently disabled; its flow binding is released. */
  retired?: boolean;
  credential_version: number;
  grant: CiGrant;
  /**
   * Fixed at provisioning. `shared`: the flow admits several projects; the
   * identity is still bound to `grant.project_id` only.
   */
  binding_mode?: 'dedicated' | 'shared';
  repository_identifier: string;
  repository_slug: string;
  tracker_type: string;
  keys: CiKey[];
}
export interface CiCapabilities {
  available: boolean;
  can_view: boolean;
  can_manage: boolean;
  supported_actions: CiAction[];
}
export interface CiPreview {
  flow_name?: string | null;
  grant: CiGrant;
  repository_identifier: string;
  repository_slug: string;
  tracker_type: string;
  binding_mode?: 'dedicated' | 'shared';
  /** `server`, or the named private pool of a read-only host-profile review. */
  runner_pool: string;
}
export interface CiIssued {
  key_id: string;
  token: string;
  secret_note: string;
  principal_id?: string;
  identity?: CiIdentity;
}
export interface CiSubscriptionIssued {
  id: string;
  url: string;
  event_types: ['flow.execution.finished'];
  secret: string;
}
const BASE = REST_API_PREFIX + '/ci-identities';
const id = encodeURIComponent;
async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  revision?: number,
  options: Pick<AuthFetchOptions, 'noReplay'> = {}
): Promise<T> {
  const response = await fetchWithAuth(BASE + path, {
    ...options,
    method,
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/json',
      ...(revision === undefined
        ? {}
        : { 'If-Match': JSON.stringify(String(revision)) }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  // Never include a server error body, which might contain credential material.
  if (!response.ok)
    throw new Error(
      'Restricted CI request could not be completed. Refresh permissions and check the resource binding.'
    );
  return response.status === 204 ? (undefined as T) : response.json();
}
/**
 * The console shell reads the capabilities on every page and the CI
 * identities page reads them as it mounts, in the same moment. These reads
 * are `no-store`, which `fetchWithAuth` never coalesces, so the two callers
 * share one request here. Nothing is kept once it settles.
 */
let capabilitiesInFlight: Promise<CiCapabilities> | null = null;
function readCapabilities(): Promise<CiCapabilities> {
  if (!capabilitiesInFlight) {
    capabilitiesInFlight = request<CiCapabilities>('/capabilities').finally(
      () => {
        capabilitiesInFlight = null;
      }
    );
  }
  return capabilitiesInFlight;
}
export interface SharedBinding {
  flow_id: string;
  name: string;
  read_only: boolean;
  projects: {
    project_id: string;
    name: string | null;
    repository_slug: string | null;
    identities: number;
    /** Older servers list checkout projects without reporting trigger selection. */
    trigger_selected?: boolean;
  }[];
  revision: number;
}

export const ciAdministration = {
  bind: (name: string, grant: CiGrant): Promise<CiIdentity> =>
    request('/directory', 'POST', { name, grant }),
  shared: (flow: string): Promise<SharedBinding> =>
    request('/shared-flows/' + id(flow)),
  share: (
    flow: string,
    project_ids: string[],
    revision: number
  ): Promise<SharedBinding> =>
    // If-Match covers the revision, but only the editor rechecks binding counts.
    request('/shared-flows/' + id(flow), 'PUT', { project_ids }, revision, {
      noReplay: true,
    }),
  dispatch: (
    principal: string,
    key_id: string,
    event_type: string,
    token: string,
    description: string
  ): Promise<CiSubscriptionIssued> =>
    request('/' + id(principal) + '/github-dispatch-subscriptions', 'POST', {
      key_id,
      event_type,
      token,
      description,
    }),
  replace: (
    principal: string,
    endpoint: string,
    token: string
  ): Promise<void> =>
    request(
      '/' +
        id(principal) +
        '/github-dispatch-subscriptions/' +
        id(endpoint) +
        '/token',
      'PUT',
      { token }
    ),

  capabilities: (): Promise<CiCapabilities> => readCapabilities(),
  list: (): Promise<CiIdentity[]> => request(''),
  get: (principal: string): Promise<CiIdentity> => request(`/${id(principal)}`),
  preview: (grant: CiGrant): Promise<CiPreview> =>
    request('/preview', 'POST', { grant }),
  create: (
    name: string,
    grant: CiGrant,
    expires_at?: string
  ): Promise<CiIssued> =>
    request('', 'POST', { name, grant, ...(expires_at ? { expires_at } : {}) }),
  change: (
    principal: string,
    update: { grant?: CiGrant; enabled?: boolean }
  ): Promise<CiIdentity> => request(`/${id(principal)}`, 'PATCH', update),
  issue: (principal: string, expires_at?: string): Promise<CiIssued> =>
    request(`/${id(principal)}/keys`, 'POST', expires_at ? { expires_at } : {}),
  rotate: (
    principal: string,
    key: string,
    expires_at?: string
  ): Promise<CiIssued> =>
    request(
      `/${id(principal)}/keys/${id(key)}/rotate`,
      'POST',
      expires_at ? { expires_at } : {}
    ),
  retire: (principal: string): Promise<CiIdentity> =>
    request(`/${id(principal)}/retire`, 'POST'),
  revoke: (principal: string, key: string): Promise<void> =>
    request(`/${id(principal)}/keys/${id(key)}`, 'DELETE'),
  subscribe: (
    principal: string,
    key_id: string,
    url: string,
    description: string
  ): Promise<CiSubscriptionIssued> =>
    request(`/${id(principal)}/subscriptions`, 'POST', {
      key_id,
      url,
      description,
      event_types: ['flow.execution.finished'],
    }),
};
export function completeCiCapabilities(
  capabilities: CiCapabilities | null
): boolean {
  return (
    capabilities?.available === true &&
    Array.isArray(capabilities.supported_actions) &&
    capabilities.supported_actions.length === CI_ACTIONS.length &&
    CI_ACTIONS.every((action) =>
      capabilities.supported_actions.includes(action)
    )
  );
}
