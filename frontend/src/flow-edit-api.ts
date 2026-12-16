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

/** Setting names as the editor labels them. Unknown fields keep their key. */
const FIELD_LABELS: Record<string, string> = {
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
  schedule_config: 'Schedule',
  webhook_config: 'Webhook',
  allowed_mcp_tools: 'Tools',
  allowed_mcp_servers: 'Tool servers',
  callable_flows: 'Flows it may run',
  git_clone_config: 'Checkout',
  notifications: 'Notifications',
  custom_commands: 'Custom commands',
  max_iterations: 'Turn limit',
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

/** "Agent settings › max_turns" for a dotted field. */
export function fieldLabel(field: string): string {
  const [head, ...rest] = field.split('.');
  const label = FIELD_LABELS[head!] ?? head!;
  return rest.length ? `${label} › ${rest.join('.')}` : label;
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
