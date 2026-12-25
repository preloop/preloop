import { REST_API_PREFIX } from './api-path';
/**
 * Console client for one account's session summary setting.
 *
 * Reading takes `view_runtime_sessions`; saving takes `edit_ai_models`, the
 * permission that guards the account's default model. Shapes follow
 * openapi.yaml.
 */
import { extractErrorMessage, fetchWithAuth } from './api';
import { formatAbsoluteTime } from './utils/date';

export interface SessionSummaryModel {
  id: string;
  name: string;
  provider_name: string;
}

export interface SessionSummarySetting {
  enabled: boolean;
  off_since: string | null;
  /** True when repeated failures turned summaries off, not a person. */
  auto_disabled: boolean;
  /** Why summaries are off, in plain words and without a final period. */
  off_reason: string | null;
  last_failure_model: string | null;
  failure_threshold: number;
  ai_model_id: string | null;
  /** `deleted` and `unavailable`: the default model writes instead. */
  model_state: 'default' | 'chosen' | 'deleted' | 'unavailable';
  chosen_model_name: string | null;
  effective_model_name: string | null;
  default_model_name: string | null;
  model_help: string;
  can_edit: boolean;
  /** Empty for someone who may not save. */
  models: SessionSummaryModel[];
}

export interface SessionSummarySettingUpdate {
  enabled?: boolean;
  /** Null means the account's default model. */
  ai_model_id?: string | null;
}

const PATH = `${REST_API_PREFIX}/runtime-sessions/settings/summaries`;

/** The setting's card on the account settings page. */
export const SESSION_SUMMARIES_HREF =
  '/console/settings/account#session-summaries';

async function request(init?: RequestInit): Promise<SessionSummarySetting> {
  const response = await fetchWithAuth(PATH, {
    ...init,
    passive: !init?.method,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      extractErrorMessage(
        body?.detail?.message ? { detail: body.detail.message } : body,
        response.status === 403
          ? 'You need access to the account’s model settings to change this.'
          : 'Could not load the session summary setting.'
      )
    );
  }
  return response.json();
}

/** Reads the setting. Passive: a refusal here must not open a dialog. */
export function getSessionSummarySetting(): Promise<SessionSummarySetting> {
  return request();
}

/** Saves what is given and leaves the rest as it is. */
export function updateSessionSummarySetting(
  update: SessionSummarySettingUpdate
): Promise<SessionSummarySetting> {
  return request({
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(update),
  });
}

/** "Off since Dec 25, 2026, 5:10 AM: the summary model did not answer …". */
export function summariesOffLine(
  since: string | null | undefined,
  reason: string | null | undefined
): string {
  const at = formatAbsoluteTime(since);
  return `Off${at ? ` since ${at}` : ''}${reason ? `: ${reason}` : ''}.`;
}

/** The same words inside "Session summaries are …". */
export function summariesOffClause(
  since: string | null | undefined,
  reason: string | null | undefined
): string {
  return summariesOffLine(since, reason).replace(/^Off/, 'off');
}
