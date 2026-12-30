import { fetchWithAuth, FlowRevisionConflictError } from './api';
import { REST_API_PREFIX } from './api-path';
import type { AccessSample } from './components/what-this-allows';

/** One changed setting. `field` is dotted for a key inside an object. */
export interface FlowFieldChange {
  field: string;
  before: unknown;
  after: unknown;
  kind: 'changed' | 'added' | 'removed';
}

export interface FlowEditRepository {
  id: string;
  name: string;
  change: 'kept' | 'added' | 'removed';
}

/** What `POST /flows/{id}/edit-preview` returns. Holds no secret values. */
export interface FlowEditReview {
  revision: number | null;
  changes: FlowFieldChange[];
  repositories: FlowEditRepository[];
  repository_total: number;
  access_changed: boolean;
  samples: AccessSample[];
  unknowns: string[];
}

/** A preview that the server refused for a reason the person can act on. */
export class FlowEditPreviewError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
    this.name = 'FlowEditPreviewError';
  }
}

/**
 * Review an unsaved edit: the server validates it like a save and writes
 * nothing. A stale `revision` throws `FlowRevisionConflictError`, the same
 * error a save would raise, so the editor offers Compare again.
 */
export async function previewFlowEdit(
  flowId: string,
  changes: Record<string, unknown>,
  revision: number | null | undefined,
  signal?: AbortSignal
): Promise<FlowEditReview> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (typeof revision === 'number') headers['If-Match'] = `"${revision}"`;
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${encodeURIComponent(flowId)}/edit-preview`,
    {
      method: 'POST',
      headers,
      body: JSON.stringify({ changes }),
      signal,
    }
  );
  if (response.status === 412) {
    const etag = response.headers?.get?.('ETag') ?? '';
    const current = Number(etag.replace(/[^0-9]/g, ''));
    throw new FlowRevisionConflictError(
      etag && Number.isFinite(current) ? current : null
    );
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    throw new FlowEditPreviewError(
      typeof detail === 'string'
        ? detail
        : response.status === 403
          ? 'Only flow editors can change this flow.'
          : 'Could not review the change. Try again.',
      response.status
    );
  }
  return response.json();
}

/** Setting names as the editor labels them. Other settings use words from their keys. */
const FIELD_LABELS: Record<string, string> = {
  ci_project_selection: 'CI project selection',
  name: 'Name',
  description: 'Description',
  prompt_template: 'Prompt',
  review_instructions: 'Review instructions',
  ai_model_id: 'Model',
  agent_type: 'Agent',
  agent_config: 'Agent settings',
  trigger_event_source: 'Trigger',
  trigger_event_types: 'Trigger events',
  trigger_project_ids: 'Repositories',
  trigger_organization_id: 'Organization',
  trigger_config: 'Trigger settings',
  gitlab_project_id: 'GitLab project IDs',
  schedule_config: 'Schedule',
  webhook_config: 'Webhook',
  allowed_mcp_tools: 'Tools',
  allowed_mcp_servers: 'Tool servers',
  callable_flows: 'Flows it may run',
  git_clone_config: 'Checkout',
  notifications: 'Notifications',
  custom_commands: 'Custom commands',
  max_iterations: 'Turn limit',
  max_total_tokens: 'Token limit',
  max_budget: 'Spend limit',
  timeout_seconds: 'Time limit',
  is_enabled: 'Enabled',
  result_schema: 'Result schema',
  validate_result: 'Validate result',
  precheck: 'Pre-check',
  runner_pool: 'Runner',
  icon: 'Icon',
  chat_alias: 'Chat name',
};

/** Render each level in the same vocabulary as the form. */
export function fieldLabel(field: string): string {
  return field
    .split('.')
    .map((part) => {
      if (Object.prototype.hasOwnProperty.call(FIELD_LABELS, part))
        return FIELD_LABELS[part];
      const words = part.replace(/_/g, ' ');
      return words.charAt(0).toUpperCase() + words.slice(1);
    })
    .join(' › ');
}

/** Compare JSON objects independently of property order. Array order matters. */
export function sameSetting(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (
    !left ||
    !right ||
    typeof left !== 'object' ||
    typeof right !== 'object' ||
    Array.isArray(left) !== Array.isArray(right)
  )
    return false;
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every(
      (key) =>
        Object.prototype.hasOwnProperty.call(right, key) &&
        sameSetting(
          (left as Record<string, unknown>)[key],
          (right as Record<string, unknown>)[key]
        )
    )
  );
}

/** Show the changed leaf only when all sibling settings are unchanged. */
export function describeSettingChange(
  change: FlowFieldChange
): FlowFieldChange {
  const dispatch = change.field === 'agent_config.dispatch';
  if (
    !dispatch &&
    !['trigger_config', 'trigger_config.filter_conditions'].includes(
      change.field
    )
  )
    return change;
  const key = dispatch ? 'enabled' : 'gitlab_project_id';
  const { [key]: before, ...oldSettings } = (change.before ?? {}) as Record<
    string,
    unknown
  >;
  const { [key]: after, ...newSettings } = (change.after ?? {}) as Record<
    string,
    unknown
  >;
  if (
    (before === undefined && after === undefined) ||
    !sameSetting(oldSettings, newSettings)
  )
    return change;
  return {
    field: change.field + '.' + key,
    before,
    after,
    kind:
      after === undefined
        ? 'removed'
        : before === undefined
          ? 'added'
          : 'changed',
  };
}

/** Keep the exact same sparse body for review, reconfirmation and save. */
export function flowEditChanges(
  saved: object,
  fields: Record<string, unknown>
): Record<string, unknown> {
  const values = saved as Record<string, unknown>;
  return structuredClone(
    Object.fromEntries(
      Object.entries(fields).filter(
        ([key, value]) =>
          value !== undefined && !sameSetting(values[key], value)
      )
    )
  );
}

/** A value as one short line: text as is, lists and objects compact. */
export function valueText(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'None';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return String(value);
  if (Array.isArray(value)) {
    if (!value.length) return 'None';
    return value
      .map((item) =>
        item && typeof item === 'object'
          ? String(
              (item as Record<string, unknown>).tool_name ??
                (item as Record<string, unknown>).name ??
                JSON.stringify(item)
            )
          : String(item)
      )
      .join(', ');
  }
  return JSON.stringify(value);
}

/** Fields whose change alters what future runs are given. */
export const RUN_INPUT_FIELDS = new Set([
  'prompt_template',
  'ai_model_id',
  'agent_type',
  'review_instructions',
]);
