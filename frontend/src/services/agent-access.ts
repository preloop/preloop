/**
 * Create a production agent with its own key and an explicit tool list in one
 * server operation, then follow it to its first gateway read.
 *
 * Secrets: the one-time key and any service sign-in live only in the
 * component's memory. Nothing here logs, caches or stores a request or a
 * response body, and a mutation is never retried automatically.
 */
import { NOT_REACHED } from '../utils/save-failure';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { EffectiveAccess } from '../components/effective-access-preview';

const ROOT = `${REST_API_PREFIX}/account/agents/with-access`;

/** The public choices the server reviews. A service secret is never one. */
export interface AgentAccessSelection {
  operation_id: string;
  display_name: string;
  owner_user_id: string;
  expires_in_days: number;
  /** Exact `<server id>/<upstream tool name>` routes with a read hint. */
  reads: string[];
  /** Exact routes with an explicit write hint, each held for approval. */
  writes: string[];
  /** Exact routes their server does not mark, which this person says only read. */
  treat_as_read?: string[];
  workflow_id?: string;
}

export interface AgentAccessComparison {
  tool_id: string;
  reason: string | null;
  before: EffectiveAccess;
  preview: EffectiveAccess;
}

export interface AgentProviderPlan {
  server_id: string;
  server_name: string;
  mode: 'service' | 'shared' | 'none';
  auth_type: string;
  credential_kind?: 'key' | null;
  agent_key_header?: string | null;
}

export interface AgentAccessDestination {
  id: string;
  name: string;
  reviewers: string;
  channel: string;
  timeout: number;
  unanswered: string;
  required: number;
  ready: boolean;
}

export interface AgentAccessReview {
  revision: string;
  can_create: boolean;
  read_only: boolean;
  selection_name: string;
  providers: AgentProviderPlan[];
  service_server_ids: string[];
  workflow: AgentAccessDestination | null;
  samples: AgentAccessComparison[];
  /**
   * The relative path the agent will use, known before creation. Nothing
   * answers there until the agent exists.
   */
  endpoint?: string;
}

export type AgentAccessState =
  'waiting' | 'verified' | 'revoked' | 'expired' | 'changed' | 'cancelled';

export interface AgentAccessReceipt {
  operation_id: string;
  state: AgentAccessState;
  agent_id?: string;
  credential_id?: string;
  api_key_id?: string;
  tool_set_id?: string;
  expires_at?: string;
  /** Relative path such as `/mcp/v1/sets/<slug>`. Never carries a secret. */
  endpoint?: string;
  revision?: string;
  first_use?: { case_id: string; tool_name: string; at: string };
  agent_name?: string;
  /** The key's last use after issue, while waiting. */
  connected_at?: string;
  /** Recent calls on this key, newest first, while waiting. */
  arrivals?: AgentArrival[];
}

/** A call that arrived as this agent on this key. Never arguments or results. */
export interface AgentArrival {
  case_id: string;
  tool_name: string;
  at: string;
  result: 'allowed' | 'held' | 'refused' | 'failed';
}

/** Only the first successful issue or a replacement carries `token`. */
export interface AgentAccessIssuance extends AgentAccessReceipt {
  token?: string;
}

/**
 * A refused or failed call. `uncertain` means the write may have committed:
 * the reply was lost or the server could not say, so the caller must read
 * the receipt before doing anything else.
 */
export class AgentAccessError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly uncertain = false
  ) {
    super(message);
    this.name = 'AgentAccessError';
  }
}

const WORDS: Record<number, string> = {
  401: 'Check your sign-in and review the selection before trying again.',
  403: 'You no longer have permission to do this. An account admin can review your access.',
  404: 'This agent, selection or connection is no longer available.',
  409: 'Access changed since you reviewed it. Review the selection again.',
  422: 'Check the owner, tools, sign-ins and approval route.',
};

/** The server's refusal for a caller that is not a browser sign-in. */
const PERSON_ONLY = 'Sign in to the console to make this change.';
export const SIGN_IN_REQUIRED =
  'This step needs a browser sign-in to the console. An API token, a CLI sign-in or acting as another person cannot preview or give agent access.';

async function send<T>(
  path: string,
  init: RequestInit & { signal?: AbortSignal },
  mutation: boolean
): Promise<T> {
  let response: Response;
  try {
    response = await fetchWithAuth(ROOT + path, {
      ...init,
      ...(mutation ? { noReplay: true, redirect: 'error' as const } : {}),
      cache: 'no-store',
      headers: init.body ? { 'Content-Type': 'application/json' } : undefined,
    });
  } catch (error) {
    if ((error as Error)?.name === 'AbortError') throw error;
    // The request may have reached the server. Only a receipt can tell.
    throw new AgentAccessError(
      mutation
        ? 'The reply was lost. Checking what the server saved.'
        : NOT_REACHED,
      0,
      mutation
    );
  }
  if (response.ok) return (await response.json()) as T;
  const detail = await response
    .json()
    .then((body: { detail?: unknown }) => body?.detail)
    .catch(() => undefined);
  // The server refuses these steps to an API token, a CLI session or an
  // operator acting as someone: say that, not that permission was lost.
  const known =
    response.status === 403 && detail === PERSON_ONLY
      ? SIGN_IN_REQUIRED
      : WORDS[response.status];
  const message =
    known ??
    (typeof detail === 'string' && response.status < 500
      ? detail
      : 'The server could not finish this. Checking what it saved.');
  throw new AgentAccessError(
    message,
    response.status,
    mutation && response.status >= 500
  );
}

/** One schema-checked call to predict, never to run. */
export interface AgentDraftCall {
  tool_id: string;
  arguments: Record<string, unknown>;
  schema_revision: string;
}

/**
 * Review a draft. Writes nothing and accepts no credentials. With `call`,
 * the reply also predicts that one call (reason `custom`); nothing runs.
 */
export function previewAgentAccess(
  selection: AgentAccessSelection,
  signal?: AbortSignal,
  call?: AgentDraftCall
): Promise<AgentAccessReview> {
  return send(
    '/preview',
    {
      method: 'POST',
      body: JSON.stringify(call ? { ...selection, call } : selection),
      signal,
    },
    false
  );
}

/** Commit the reviewed draft. The only reply that carries the new key. */
export function createAgentWithAccess(
  selection: AgentAccessSelection,
  revision: string,
  services: { server_id: string; token: string }[]
): Promise<AgentAccessIssuance> {
  return send(
    '',
    {
      method: 'POST',
      body: JSON.stringify({ ...selection, revision, services }),
    },
    true
  );
}

/** Recover a lost reply. Never returns a key. */
export function readAgentAccess(
  operationId: string,
  signal?: AbortSignal
): Promise<AgentAccessReceipt> {
  return send(
    `/${encodeURIComponent(operationId)}`,
    { method: 'GET', signal },
    false
  );
}

/**
 * Revoke the pending key, or block a creation still in flight when no
 * credential is known yet. A verified setup cannot be cancelled.
 */
export function cancelAgentAccess(
  operationId: string,
  credentialId?: string
): Promise<AgentAccessReceipt> {
  const query = credentialId
    ? `?credential_id=${encodeURIComponent(credentialId)}`
    : '';
  return send(
    `/${encodeURIComponent(operationId)}${query}`,
    { method: 'DELETE' },
    true
  );
}

/** Revoke a lost key and issue its replacement in one operation. */
export function replaceAgentKey(
  operationId: string,
  credentialId: string,
  revision: string
): Promise<AgentAccessIssuance> {
  return send(
    `/${encodeURIComponent(operationId)}/replace`,
    {
      method: 'POST',
      body: JSON.stringify({ credential_id: credentialId, revision }),
    },
    true
  );
}

/** The scoped tool endpoint on this gateway, without any secret in it. */
export function endpointUrl(endpoint: string | undefined): string {
  if (!endpoint || !endpoint.startsWith('/mcp/v1/')) return '';
  return window.location.origin + endpoint;
}

/** A tool from the existing inventory, as the selection needs it. */
export interface SelectableTool {
  /** `<server id>/<upstream tool name>`. */
  id: string;
  name: string;
  server_id: string;
  server_name: string;
  /** True for a read, false for a write, null when the server gave no hint. */
  read_only: boolean | null;
}

interface InventoryTool {
  name?: string;
  source?: string;
  source_id?: string | null;
  source_name?: string;
  upstream_name?: string | null;
  read_only_hint?: boolean | null;
  shadowed?: boolean;
  missing_tool?: boolean;
  is_supported?: boolean;
}

/**
 * Upstream server tools only, never built-ins or native tools, each with
 * the exact route the server checks.
 */
export function selectableTools(rows: InventoryTool[]): SelectableTool[] {
  const seen = new Set<string>();
  const tools: SelectableTool[] = [];
  for (const row of rows) {
    if (row.source !== 'mcp' || !row.source_id) continue;
    if (row.shadowed || row.missing_tool || row.is_supported === false)
      continue;
    const name = row.upstream_name || row.name || '';
    if (!name || name.includes('*')) continue;
    const id = `${row.source_id}/${name}`;
    if (seen.has(id)) continue;
    seen.add(id);
    tools.push({
      id,
      name: row.name || name,
      server_id: row.source_id,
      server_name: row.source_name || 'Server',
      read_only:
        row.read_only_hint === true
          ? true
          : row.read_only_hint === false
            ? false
            : null,
    });
  }
  return tools.sort(
    (a, b) =>
      a.server_name.localeCompare(b.server_name) ||
      a.name.localeCompare(b.name) ||
      a.id.localeCompare(b.id)
  );
}

/** A key of this agent. Metadata only: no secret, hash or prefix. */
export interface AgentKeyBinding {
  credential_id: string;
  api_key_id: string;
  name: string;
  /** Null for a key that no tool set limits. */
  tool_set_id: string | null;
  expires_at: string | null;
  can_call: boolean;
}

/** A direct or inherited ceiling on this agent. */
export interface AgentSetBinding {
  source: string;
  label: string;
  tool_set_id: string;
  name: string;
  inherited: boolean;
}

/** The agent's saved access: only what a comparison needs here. */
export interface AgentSavedAccess {
  agent_id: string;
  owner_user_id: string | null;
  revision: string;
  credentials?: AgentKeyBinding[];
  assignments?: AgentSetBinding[];
}

/**
 * What to compare with the saved access. Use an issued key
 * (`credential_id`) or a hypothetical key bound to a tool set
 * (`key_tool_set_id`), never both.
 */
export interface AgentAccessOverlay {
  owner_user_id?: string;
  credential_id?: string;
  key_tool_set_id?: string;
  tool_ids?: string[];
  call?: AgentDraftCall;
}

/** Saved access plus the outcomes of each compared call. */
export interface AgentProjectedAccess extends AgentSavedAccess {
  samples: AgentAccessComparison[];
}

async function agentRequest<T>(
  path: string,
  init: RequestInit & { signal?: AbortSignal }
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/agents${path}`, {
    ...init,
    cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (response.ok) return (await response.json()) as T;
  throw new AgentAccessError(
    WORDS[response.status] ?? 'Could not load a reliable preview.',
    response.status
  );
}

/** Read the revision a change to this agent must be reviewed against. */
export function readSavedAgentAccess(
  agentId: string,
  signal?: AbortSignal
): Promise<AgentSavedAccess> {
  return agentRequest(`/${encodeURIComponent(agentId)}/access`, {
    method: 'GET',
    signal,
  });
}

/** Compare saved access with an owner, key or call overlay. Writes nothing. */
export function previewSavedAgent(
  agentId: string,
  revision: string,
  overlay: AgentAccessOverlay,
  signal?: AbortSignal
): Promise<AgentProjectedAccess> {
  return agentRequest(`/${encodeURIComponent(agentId)}/access/preview`, {
    method: 'POST',
    body: JSON.stringify({ revision, ...overlay }),
    signal,
  });
}

/** Compare saved access with a proposed owner. Writes nothing. */
export function previewAgentOwner(
  agentId: string,
  revision: string,
  ownerUserId: string,
  signal?: AbortSignal
): Promise<AgentProjectedAccess> {
  return previewSavedAgent(
    agentId,
    revision,
    { owner_user_id: ownerUserId },
    signal
  );
}
