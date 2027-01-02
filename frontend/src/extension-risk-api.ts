/**
 * Risk checks of extension text: what is left to check, starting it, one
 * result with its quoted lines and the account's setting.
 *
 * A check is advice. Nothing here approves or denies anything.
 */
import { extractErrorMessage, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';

/** Waiting items by the state of their check. Each counts once. */
export interface RiskCounts {
  unchecked: number;
  checking: number;
  /** The whole text was read and no risk was found. */
  clear: number;
  look: number;
  high: number;
  /** No risk was found in the part that could be read. */
  partial: number;
  failed: number;
  /** No text is stored, so nothing can be checked. */
  unreadable: number;
  /** An agent type, or several open versions: no single version to check. */
  no_version: number;
  /** Hooks whose whole command is one Preloop writes. Older servers omit it. */
  own?: number;
}

export interface RiskOverview {
  auto_check: boolean;
  can_change_auto: boolean;
  model_id: string | null;
  model_name: string | null;
  /** The calls count toward the plan's model allowance. */
  included_model: boolean;
  counts: RiskCounts;
  to_check: number;
  input_tokens: number;
  output_tokens: number;
  /** Null when the model has no known price. */
  cost_usd: number | null;
  problem: string | null;
  last_failure: string | null;
}

export interface RiskFinding {
  category: string;
  label: string;
  file: string;
  line: number;
  quote: string;
  why: string;
  by: 'model' | 'code';
}

export interface RiskResult {
  status: 'waiting' | 'running' | 'done' | 'failed';
  risk: 'none' | 'look' | 'high' | null;
  coverage: 'full' | 'partial' | 'none' | null;
  model_name: string | null;
  checked_at: string | null;
  failure: string | null;
  summary: string;
  findings: RiskFinding[];
  unread: Array<{ name: string; reason: string }>;
  redacted: boolean;
  baseline_missing: boolean;
}

export interface RiskSettings {
  auto_check: boolean;
  ai_model_id: string | null;
  model_state: 'default' | 'chosen' | 'unavailable';
  chosen_model_name: string | null;
  effective_model_name: string | null;
  default_model_name: string | null;
  can_edit: boolean;
  /** Checks run as the person who turns them on, who must be able to review. */
  can_turn_on: boolean;
  models: Array<{ id: string; name: string; provider_name: string }>;
}

/** The setting's card on the account settings page. */
export const RISK_SETTINGS_HREF = '/console/settings/account#extension-risk';

const CHECKS = `${REST_API_PREFIX}/agents/extension-risk`;
const SETTINGS = `${REST_API_PREFIX}/account/extension-risk/settings`;

export class RiskRequestError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

async function send<T>(
  path: string,
  failed: string,
  init?: RequestInit
): Promise<T> {
  const response = await fetchWithAuth(path, {
    ...init,
    ...(init?.body && { headers: { 'Content-Type': 'application/json' } }),
    passive: !init?.method,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new RiskRequestError(
      extractErrorMessage(
        body?.detail?.message ? { detail: body.detail.message } : body,
        failed
      ),
      response.status
    );
  }
  return response.json() as Promise<T>;
}

export function getRiskOverview(signal?: AbortSignal): Promise<RiskOverview> {
  return send(CHECKS, 'Could not load the risk checks.', { signal });
}

/**
 * Check everything that waits and has no result.
 *
 * @param modelId The model the person was shown. Another one answers 409.
 * @param autoCheck Also check new changes from now on.
 */
export function startRiskChecks(
  modelId: string,
  autoCheck: boolean
): Promise<RiskOverview> {
  return send(`${CHECKS}/checks`, 'Could not start the check.', {
    method: 'POST',
    body: JSON.stringify({ model_id: modelId, auto_check: autoCheck }),
  });
}

/** Read one result with its quotes. Every read is recorded on the server. */
export function getRiskResult(
  kind: string,
  contentHash: string,
  baselineHash?: string | null
): Promise<RiskResult> {
  const query = baselineHash
    ? `?baseline_hash=${encodeURIComponent(baselineHash)}`
    : '';
  return send(
    `${REST_API_PREFIX}/agents/extension-content/${encodeURIComponent(kind)}/${encodeURIComponent(contentHash)}/risk${query}`,
    'Could not load what the check found.'
  );
}

export function getRiskSettings(): Promise<RiskSettings> {
  return send(SETTINGS, 'Could not load the risk check setting.');
}

/** Saves what is given and leaves the rest as it is. */
export function updateRiskSettings(update: {
  auto_check?: boolean;
  ai_model_id?: string | null;
}): Promise<RiskSettings> {
  return send(SETTINGS, 'Could not save the setting.', {
    method: 'PUT',
    body: JSON.stringify(update),
  });
}

export interface InventoryIdentity {
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
}

interface RiskVersion {
  extension_kind: string;
  content_hash: string;
  baseline_hash: string | null;
}

export interface RiskEntry extends InventoryIdentity {
  skill_origin?: string | null;
  content_hash: string | null;
  baseline_hash: string | null;
  problem: string | null;
  check: import('./utils/extension-risk').RiskCheck;
}

export interface InventoryPlan {
  entries: RiskEntry[];
  items: RiskVersion[];
  model_id: string | null;
  problem: string | null;
  input_tokens: number;
  output_tokens: number;
  models: Array<
    RiskSettings['models'][number] & {
      cost_usd: number | null;
      included_model: boolean;
      confirmation: string;
    }
  >;
}

export function previewInventoryRisk(
  selection?: InventoryIdentity[]
): Promise<InventoryPlan> {
  return send(
    CHECKS + '/inventory',
    'Could not load the inventory risk check.',
    {
      method: 'POST',
      body: JSON.stringify({ selection }),
    }
  );
}

export function checkInventory(body: {
  inventory: true;
  items: RiskVersion[];
  model_id: string;
  confirmation: string;
}): Promise<RiskOverview> {
  return send(CHECKS + '/checks', 'Could not start the inventory check.', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}
