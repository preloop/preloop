import { REST_API_PREFIX } from '../api-path';
import { fetchWithAuth } from '../api';

export interface SsoConnection {
  id: string;
  account_id: string;
  protocol: 'oidc' | 'saml';
  name: string;
  enabled: boolean;
  oidc_issuer: string | null;
  oidc_client_id: string | null;
  oidc_client_secret_set: boolean;
  oidc_client_secret_last4: string;
  oidc_scopes: string[];
  groups_claim: string | null;
  saml_idp_entity_id: string | null;
  saml_idp_sso_url: string | null;
  saml_idp_metadata_url: string | null;
  saml_idp_certs: string[];
  saml_sp_signing_key_set: boolean;
  saml_want_assertions_signed: boolean;
  default_role: string;
  jit_enabled: boolean;
  attribute_mapping: Record<string, string>;
  // Fields are omitted by older servers.
  test_sign_in_url?: string | null;
  oidc_callback_url?: string | null;
  test_sign_in_method?: 'POST';
  current_admin_test_valid?: boolean;
  saml_metadata_url?: string | null;
  saml_sp_certificate?: string | null;
  saml_acs_url?: string | null;
}

export interface SsoDomain {
  id: string;
  domain: string;
  verified: boolean;
  verified_at: string | null;
  txt_record_name: string;
  txt_record_value: string;
}

export interface SsoPolicy {
  enforce: boolean;
  break_glass_owner_ids: string[] | null;
  session_max_age_seconds: number | null;
}

export interface SamlMetadataPreview {
  saml_idp_entity_id: string;
  saml_idp_sso_url: string;
  saml_idp_certs: string[];
}

export interface SsoMapping {
  id: string;
  connection_id: string;
  idp_group: string;
  team_id: string | null;
  role: string | null;
  /** True when the directory no longer has the group. Omitted without a sync. */
  group_missing?: boolean;
}

/** Integer totals of one directory pass or preview; absent keys mean zero. */
export type DirectoryCounts = Partial<
  Record<
    | 'users_read_count'
    | 'groups_read_count'
    | 'governed_count'
    | 'active_count'
    | 'unmatched_count'
    | 'offboard_count'
    | 'restore_count'
    | 'role_change_count'
    | 'group_missing_count'
    | 'owner_skipped_count'
    | 'seat_refused_count',
    number
  >
>;

/** Settings and status of a connection's directory sync. The key is never here. */
export interface DirectorySync {
  configured: true;
  provider: 'google';
  enabled: boolean;
  mode: 'preview' | 'enforce';
  customer_id: string | null;
  credential_set: boolean;
  service_account_email: string | null;
  service_account_key_id: string | null;
  delegated_subject: string | null;
  interval_seconds: number;
  stale_after_seconds: number;
  require_mapped_group: boolean;
  next_run_at: string | null;
  last_attempt_at: string | null;
  last_success_at: string | null;
  last_error_code: string | null;
  consecutive_failures: number;
  last_result: DirectoryCounts;
  hold_reason: string | null;
  stale_applied_at: string | null;
}

export type DirectoryStatus = DirectorySync | { configured: false };

export interface DirectoryUpdate {
  enabled: boolean;
  mode: 'preview' | 'enforce';
  customer_id: string;
  delegated_subject: string | null;
  interval_seconds: number;
  stale_after_seconds: number;
  require_mapped_group: boolean;
  /** Write-only JSON text of the key file; omitted to keep the saved key. */
  service_account_key?: string;
}

export interface DirectoryCheck {
  name: 'token' | 'read_users' | 'read_groups';
  ok: boolean;
  reason_code: string | null;
}

export interface DirectoryPreviewRow {
  email: string;
  change: 'remove' | 'restore' | 'roles' | 'unmatched' | 'owner_skipped';
  state: 'active' | 'suspended' | 'archived' | 'deleted' | 'unmatched';
}

export interface DirectoryPreview {
  generated_at: string | null;
  counts: DirectoryCounts;
  /** At most 200 rows; `rows_total` is the size of the whole plan. */
  rows: DirectoryPreviewRow[];
  rows_total: number;
}

export interface DirectoryGroup {
  email: string;
  name: string;
}

export interface ScimToken {
  id: string;
  name: string;
  prefix: string;
  /** Null for tokens created before tokens were bound to a connection; they cannot provision. */
  connection_id?: string | null;
  created_at: string;
  last_used_at?: string | null;
  revoked_at: string | null;
}

/** Only backend-controlled local SSO paths may navigate an authenticated browser. */
export function localSsoUrl(value: unknown): string | null {
  if (typeof value !== 'string' || !value) return null;
  try {
    const url = new URL(value, window.location.origin);
    if (
      url.origin !== window.location.origin ||
      url.username ||
      url.password ||
      url.hash ||
      !url.pathname.startsWith(`${REST_API_PREFIX}/auth/sso/`)
    )
      return null;
    return url.href;
  } catch {
    return null;
  }
}

/** Ask the server for the single eligible Workspace connection, if any. */
export async function googleSsoStart(): Promise<string | null> {
  const prefix = `${REST_API_PREFIX}/auth/sso/`;
  try {
    const response = await fetch(`${prefix}google`, {
      method: 'GET',
      credentials: 'omit',
      cache: 'no-store',
      redirect: 'error',
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) return null;
    const { sso_url: path }: { sso_url?: unknown } = await response.json();
    // Check the raw route before any URL normalization.
    if (typeof path !== 'string' || !path.startsWith(prefix)) return null;
    return /^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\/start$/.test(
      path.slice(prefix.length)
    )
      ? path
      : null;
  } catch {
    // Older servers and unavailable lookups keep email discovery usable.
    return null;
  }
}

/** Discovery uses no stored credential and never triggers token refresh. */
export async function discoverSso(email: string): Promise<string | null> {
  const response = await fetch(`${REST_API_PREFIX}/auth/sso/discover`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email }),
  });
  if (response.status === 404) return null;
  if (!response.ok)
    throw new Error(
      'Unable to check single sign-on. Try again or use another sign-in method.'
    );
  const body: { sso_url?: unknown } = await response.json();
  return localSsoUrl(body.sso_url);
}

/** An admin API refusal with safe text; `status` lets a caller tell 404 apart. */
export class SsoApiError extends Error {
  constructor(
    readonly status: number,
    message: string
  ) {
    super(message);
    this.name = 'SsoApiError';
  }
}

function errorMessage(status: number, path: string): string {
  // Validation payloads may include user input; never render them or log them.
  if (status === 422 && path === '/policy')
    return 'Complete a fresh test sign-in with the current connection configuration, verify a domain, and try again.';
  if (status === 403)
    return 'Only account owners and admins can manage single sign-on.';
  if (status === 404) return 'Single sign-on is unavailable for this account.';
  if (status === 429) return 'Please wait before trying again.';
  if (/^\/connections\/[^/]+\/directory(\/|$)/.test(path)) {
    if (status === 409)
      return 'A directory check is already running. Try again in a few minutes.';
    if (status === 422)
      return 'The directory settings were not accepted. Check the service account key and the customer ID.';
    return 'The directory request failed. Try again.';
  }
  if (status === 409) return 'This name or verified domain is already in use.';
  return 'The change could not be saved. Check the configuration and try again.';
}

async function request<T>(
  accountId: string,
  path: string,
  method = 'GET',
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/accounts/${encodeURIComponent(accountId)}/sso${path}`,
    {
      method,
      cache: 'no-store',
      ...(body === undefined
        ? {}
        : {
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          }),
    }
  );
  if (!response.ok)
    throw new SsoApiError(response.status, errorMessage(response.status, path));
  return response.status === 204 ? (undefined as T) : response.json();
}

const connectionPath = (id: string) => `/connections/${encodeURIComponent(id)}`;
const directoryPath = (id: string) => `${connectionPath(id)}/directory`;

export const ssoApi = {
  testSignIn: async (account: string, id: string): Promise<string> => {
    const result = await request<{ sso_url?: unknown }>(
      account,
      `${connectionPath(id)}/test-sign-in`,
      'POST'
    );
    const url = localSsoUrl(result.sso_url);
    if (
      !url ||
      new URL(url).pathname !==
        `${REST_API_PREFIX}/auth/sso/${encodeURIComponent(id)}/start`
    )
      throw new Error(
        'Test sign-in could not be started. Refresh settings and try again.'
      );
    return url;
  },
  importSamlMetadata: (
    account: string,
    source: { url: string } | { xml: string }
  ) =>
    request<SamlMetadataPreview>(
      account,
      '/saml/metadata/import',
      'POST',
      source
    ),
  connections: (account: string) =>
    request<SsoConnection[]>(account, '/connections'),
  saveConnection: (
    account: string,
    id: string | null,
    body: Record<string, unknown>
  ) =>
    request<SsoConnection>(
      account,
      id ? connectionPath(id) : '/connections',
      id ? 'PATCH' : 'POST',
      body
    ),
  deleteConnection: (account: string, id: string) =>
    request<void>(account, connectionPath(id), 'DELETE'),
  domains: (account: string) => request<SsoDomain[]>(account, '/domains'),
  addDomain: (account: string, domain: string) =>
    request<SsoDomain>(account, '/domains', 'POST', { domain }),
  verifyDomain: (account: string, id: string) =>
    request<SsoDomain>(
      account,
      `/domains/${encodeURIComponent(id)}/verify`,
      'POST'
    ),
  deleteDomain: (account: string, id: string) =>
    request<void>(account, `/domains/${encodeURIComponent(id)}`, 'DELETE'),
  policy: (account: string) => request<SsoPolicy>(account, '/policy'),
  savePolicy: (
    account: string,
    policy: Pick<
      SsoPolicy,
      'enforce' | 'break_glass_owner_ids' | 'session_max_age_seconds'
    >
  ) => request<SsoPolicy>(account, '/policy', 'PUT', policy),
  mappings: (account: string, connection: string) =>
    request<SsoMapping[]>(account, `${connectionPath(connection)}/mappings`),
  addMapping: (
    account: string,
    connection: string,
    body: { idp_group: string; team_id: string | null; role: string | null }
  ) =>
    request<SsoMapping>(
      account,
      `${connectionPath(connection)}/mappings`,
      'POST',
      body
    ),
  deleteMapping: (account: string, connection: string, id: string) =>
    request<void>(
      account,
      `${connectionPath(connection)}/mappings/${encodeURIComponent(id)}`,
      'DELETE'
    ),
  /**
   * Null when this server has no directory sync for the connection (404). A
   * server that has it answers `configured: false` before it is set up.
   */
  directory: async (
    account: string,
    connection: string
  ): Promise<DirectoryStatus | null> => {
    try {
      return await request<DirectoryStatus>(account, directoryPath(connection));
    } catch (error) {
      if (error instanceof SsoApiError && error.status === 404) return null;
      throw error;
    }
  },
  saveDirectory: (account: string, connection: string, body: DirectoryUpdate) =>
    request<DirectorySync>(account, directoryPath(connection), 'PUT', body),
  deleteDirectory: (account: string, connection: string) =>
    request<void>(account, directoryPath(connection), 'DELETE'),
  testDirectory: (account: string, connection: string) =>
    request<{ checks: DirectoryCheck[] }>(
      account,
      `${directoryPath(connection)}/test`,
      'POST'
    ),
  runDirectory: (account: string, connection: string) =>
    request<DirectorySync>(account, `${directoryPath(connection)}/run`, 'POST'),
  directoryPreview: (account: string, connection: string) =>
    request<DirectoryPreview>(account, `${directoryPath(connection)}/preview`),
  releaseDirectory: (account: string, connection: string) =>
    request<DirectorySync>(
      account,
      `${directoryPath(connection)}/release`,
      'POST'
    ),
  directoryGroups: (account: string, connection: string, query: string) =>
    request<DirectoryGroup[]>(
      account,
      `${directoryPath(connection)}/groups?query=${encodeURIComponent(query)}`
    ),
  tokens: (account: string) => request<ScimToken[]>(account, '/scim-tokens'),
  createToken: (account: string, name: string, connectionId: string) =>
    request<ScimToken & { token: string }>(account, '/scim-tokens', 'POST', {
      name,
      connection_id: connectionId,
    }),
  revokeToken: (account: string, id: string) =>
    request<void>(account, `/scim-tokens/${encodeURIComponent(id)}`, 'DELETE'),
};
