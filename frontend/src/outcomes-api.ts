/**
 * Console client for account-defined outcomes: units of delivered work the
 * Delivery card counts next to PRs, MRs, issues and published files.
 *
 * Five endpoints under `/outcomes/definitions`; shapes follow openapi.yaml.
 * A refusal is a 422 whose `detail.code` names the rule
 * (`outcome_definition_limit`, `already_builtin`, `invalid_dedupe_key`, ...).
 */
import { extractErrorMessage, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

const BASE = `${REST_API_PREFIX}/outcomes/definitions`;

export type FilterValue = string | number | boolean;
export type FlowStatus =
  'SUCCEEDED' | 'FAILED' | 'STOPPED' | 'TIMEOUT' | 'CANCELLED';
export type BuiltinOutcomeKind =
  'pull_request' | 'merge_request' | 'issue' | 'artifact';
export type BackfillStatus =
  'pending' | 'complete' | 'truncated' | 'not_available' | 'failed';

export interface ToolCallMatcher {
  type: 'tool_call';
  server_name: string | null;
  tool_name: string;
  argument_filters: Record<string, FilterValue>;
}

export interface FlowResultMatcher {
  type: 'flow_result';
  flow_id: string;
  statuses: FlowStatus[];
  result_filters: Record<string, FilterValue>;
}

export interface ReportedMatcher {
  type: 'reported';
  reported_type: string;
}

export type OutcomeMatcher =
  ToolCallMatcher | FlowResultMatcher | ReportedMatcher;

export interface OutcomeValue {
  amount: string;
  currency: string;
}

export interface OutcomeDefinitionIn {
  name: string;
  unit_label: string;
  project_id?: string | null;
  matcher: OutcomeMatcher;
  dedupe_key: string;
  value?: OutcomeValue | null;
  is_enabled?: boolean;
}

export interface OutcomeDefinition extends Required<OutcomeDefinitionIn> {
  id: string;
  backfill: {
    status: BackfillStatus;
    count: number | null;
    completed_at: string | null;
    window_days: number;
  };
  created_at: string;
  updated_at: string;
}

export interface OutcomeDefinitionList {
  builtin: { kind: BuiltinOutcomeKind; label: string }[];
  items: OutcomeDefinition[];
}

export interface OutcomeDefinitionDraft {
  name: string;
  unit_label: string;
  matcher: ToolCallMatcher;
  dedupe_key: 'call';
  candidate_arguments: Record<string, FilterValue>;
}

/** A refused or failed request; `code` is the API's rule name when it gave one. */
export class OutcomesApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null
  ) {
    super(message);
    this.name = 'OutcomesApiError';
  }
}

async function parse<T>(response: Response, fallback: string): Promise<T> {
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    if (detail && typeof detail === 'object' && 'message' in detail) {
      throw new OutcomesApiError(
        String(detail.message),
        response.status,
        String(detail.code ?? '') || null
      );
    }
    throw new OutcomesApiError(
      extractErrorMessage(body, fallback),
      response.status,
      null
    );
  }
  return body as T;
}

function json(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
}

export async function listOutcomeDefinitions(): Promise<OutcomeDefinitionList> {
  return parse(await fetchWithAuth(BASE), 'Could not load outcomes');
}

export async function createOutcomeDefinition(
  definition: OutcomeDefinitionIn
): Promise<OutcomeDefinition> {
  return parse(
    await fetchWithAuth(BASE, json('POST', definition)),
    'Could not save the outcome'
  );
}

export async function updateOutcomeDefinition(
  id: string,
  changes: Partial<OutcomeDefinitionIn>
): Promise<OutcomeDefinition> {
  return parse(
    await fetchWithAuth(
      `${BASE}/${encodeURIComponent(id)}`,
      json('PATCH', changes)
    ),
    'Could not save the outcome'
  );
}

export async function deleteOutcomeDefinition(id: string): Promise<void> {
  return parse(
    await fetchWithAuth(`${BASE}/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
    'Could not delete the outcome'
  );
}

export async function getOutcomeDefinitionDraft(
  auditEventId: string
): Promise<OutcomeDefinitionDraft> {
  const query = new URLSearchParams({ audit_event_id: auditEventId });
  return parse(
    await fetchWithAuth(`${BASE}/draft?${query}`),
    'Could not read that tool call'
  );
}
