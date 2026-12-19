import { REST_API_PREFIX } from './api-path';
/**
 * Console client for the account flow governor (#2542).
 *
 * One policy per account. Reads return the saved policy (or the default of
 * an account that never saved one) with the flows it holds right now; a
 * write sends the revision it was made against so two editors cannot
 * overwrite each other silently.
 */
import { extractErrorMessage, fetchWithAuth } from './api';
import {
  emptyGovernorPolicy,
  type GovernorEvaluation,
  type GovernorPolicy,
  type GovernorPolicyDraft,
} from './utils/flow-governor';

const GOVERNOR_PATH = `${REST_API_PREFIX}/flow-governor`;

/**
 * The policy changed after it was read (HTTP 412). Nothing was saved;
 * `currentRevision` is the policy's revision now.
 */
export class GovernorRevisionConflictError extends Error {
  readonly currentRevision: number | null;

  constructor(currentRevision: number | null) {
    super(
      'The governor was changed after you opened it, so nothing was saved. ' +
        'Reload to see the other change, then make your edit again.'
    );
    this.name = 'GovernorRevisionConflictError';
    this.currentRevision = currentRevision;
  }
}

function normalise(body: Partial<GovernorPolicy> | null): GovernorPolicy {
  const empty = emptyGovernorPolicy();
  return {
    ...empty,
    ...(body || {}),
    rules: Array.isArray(body?.rules) ? body!.rules : [],
    active_holds: Array.isArray(body?.active_holds) ? body!.active_holds : [],
  };
}

/**
 * Reads the policy. `passive` is for callers nobody asked (the Attention
 * loader): a refusal there must not open a dialog.
 */
export async function getFlowGovernor(
  options: { passive?: boolean } = {}
): Promise<GovernorPolicy> {
  const response = await fetchWithAuth(
    GOVERNOR_PATH,
    options.passive ? { passive: true } : {}
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(body, 'Could not load the governor'));
  }
  return normalise(await response.json());
}

export async function updateFlowGovernor(
  draft: GovernorPolicyDraft,
  options: { revision?: number | null; summary?: boolean } = {}
): Promise<GovernorPolicy> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (typeof options.revision === 'number') {
    headers['If-Match'] = `"${options.revision}"`;
  }
  const response = await fetchWithAuth(
    GOVERNOR_PATH + (options.summary ? '?summary=true' : ''),
    {
      passive: options.summary,
      method: 'PUT',
      headers,
      body: JSON.stringify(draft),
    }
  );
  if (response.status === 412) {
    const body = await response.json().catch(() => ({}));
    const current = body?.detail?.current_revision;
    throw new GovernorRevisionConflictError(
      typeof current === 'number' ? current : null
    );
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw Object.assign(
      new Error(extractErrorMessage(body, 'Could not save the governor')),
      { status: response.status }
    );
  }
  return normalise(await response.json());
}

/**
 * Which flows the policy would hold right now. Pass a draft to evaluate the
 * unsaved card; nothing is recorded either way.
 */
export async function evaluateFlowGovernor(
  options: { flowId?: string; policy?: GovernorPolicyDraft } = {}
): Promise<GovernorEvaluation> {
  const body: Record<string, unknown> = {};
  if (options.flowId) body.flow_id = options.flowId;
  if (options.policy) body.policy = options.policy;
  const response = await fetchWithAuth(`${GOVERNOR_PATH}/evaluate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorBody, 'Could not evaluate the governor')
    );
  }
  const result = (await response.json()) as Partial<GovernorEvaluation>;
  return {
    policy_revision: Number(result?.policy_revision || 0),
    flows: Array.isArray(result?.flows) ? result.flows : [],
    truncated: result?.truncated === true,
  };
}
