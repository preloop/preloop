import { extractErrorMessage, fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { MCPServer } from '../components/mcp-server-card';

/** A REST API is stored as a server with this transport. */
export const REST_TRANSPORT = 'rest-api';

export const METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'];

export type OperationState = 'current' | 'new' | 'changed' | 'removed';

/** An operation as an administrator reviews it. */
export interface RestOperationRow {
  key: string;
  method: string;
  path: string;
  tool_name: string;
  description?: string | null;
  read_only: boolean;
  selected: boolean;
  origin: 'spec' | 'manual';
  state: OperationState;
  changes: string[];
  unsupported?: string | null;
  arguments: string[];
}

export interface RestParameter {
  name: string;
  in: 'path' | 'query' | 'header';
  required?: boolean;
  description?: string | null;
  schema?: Record<string, unknown>;
}

/** An operation that a person wrote, in the form the server stores. */
export interface ManualOperation {
  method: string;
  path: string;
  name: string;
  description?: string | null;
  parameters: RestParameter[];
  body?: { required?: boolean; schema: Record<string, unknown> } | null;
}

export interface RestPreview {
  title?: string | null;
  version?: string | null;
  digest: string;
  base_urls: string[];
  auth: {
    auth_type: string;
    key_name?: string | null;
    key_in?: 'header' | 'query' | null;
  };
  operations: RestOperationRow[];
}

export interface RestApiDetails {
  server_id: string;
  base_url: string;
  read_only: boolean;
  spec_source: 'url' | 'upload' | 'manual';
  spec_url?: string | null;
  spec_title?: string | null;
  refreshed_at?: string | null;
  /** Base URLs the document names. Missing while they were never read. */
  base_urls?: string[] | null;
  revision: string;
  pending_review: number;
  operations: RestOperationRow[];
  manual_operations: ManualOperation[];
}

export type RestSource = { spec_url: string } | { content: string };

async function send<T>(
  path: string,
  method: string,
  body: unknown,
  isCurrent?: () => boolean
): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers${path}`,
    {
      method,
      isCurrent,
      // A save must reach the server once, or not at all.
      ...(method === 'GET'
        ? { cache: 'no-store' as const }
        : {
            noReplay: true,
            retryAuth: false,
            redirect: 'error' as const,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          }),
    }
  );
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(answer, 'The request failed. Try again.')
    );
  }
  return response.json() as Promise<T>;
}

export const previewRestApi = (source: RestSource, current?: () => boolean) =>
  send<RestPreview>('/rest-api/preview', 'POST', source, current);

export const createRestApi = (body: unknown, current?: () => boolean) =>
  send<{ server: MCPServer; rest_api: RestApiDetails }>(
    '/rest-api',
    'POST',
    body,
    current
  );

export const readRestApi = (id: string, current?: () => boolean) =>
  send<RestApiDetails>(`/${id}/rest-api`, 'GET', undefined, current);

export const reviewRestApi = (
  id: string,
  body: unknown,
  current?: () => boolean
) => send<RestApiDetails>(`/${id}/rest-api`, 'PUT', body, current);

export const refreshRestApi = (
  id: string,
  source: RestSource | Record<string, never>,
  current?: () => boolean
) => send<RestApiDetails>(`/${id}/rest-api/refresh`, 'POST', source, current);

export const isRead = (method: string): boolean =>
  method === 'GET' || method === 'HEAD';

/** The names of the placeholders of a path, in order. */
export function pathParameters(path: string): string[] {
  return [...path.matchAll(/\{([^{}]+)\}/g)].map((found) => found[1]);
}

/** A tool name for an operation that a person wrote. */
export function suggestedToolName(method: string, path: string): string {
  const verb =
    {
      GET: 'get',
      HEAD: 'check',
      POST: 'create',
      PUT: 'replace',
      PATCH: 'update',
      DELETE: 'delete',
    }[method] ?? method.toLowerCase();
  const words = path
    .replace(/\{[^{}]*\}/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
  return `${verb}_${words}`.replace(/_+$/, '').slice(0, 64);
}

/** The row of a definition that has not been saved yet. */
export function manualRow(operation: ManualOperation): RestOperationRow {
  return {
    key: `${operation.method} ${operation.path}`,
    method: operation.method,
    path: operation.path,
    tool_name: operation.name,
    description: operation.description,
    read_only: isRead(operation.method),
    selected: false,
    origin: 'manual',
    state: 'new',
    changes: [],
    arguments: [
      ...pathParameters(operation.path),
      ...operation.parameters
        .filter((item) => item.in !== 'path')
        .map((item) => item.name),
      ...(operation.body ? ['body'] : []),
    ],
  };
}

/** The host that receives the requests, or nothing for an incomplete address. */
export function hostOf(address: string): string {
  try {
    return new URL(address.trim()).host;
  } catch {
    return '';
  }
}
