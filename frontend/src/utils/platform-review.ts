/**
 * Review and status posted by Preloop (`git_clone_config.platform_review`).
 *
 * Pure helpers shared by the flow card that turns the posting on and the
 * execution section that shows what was posted. The rules mirror the
 * server's save-time check (`validate_platform_review_flow` and
 * `validate_platform_review_trackers`), so the console states the reason a
 * save would be refused before the operator presses Save.
 */

export type CommitState = 'success' | 'failure' | 'error';
export type ReviewAction = 'comment' | 'approve' | 'request_changes';

export interface PlatformReviewStatusConfig {
  context?: string;
  verdict_states: Record<string, CommitState>;
  incomplete_state?: 'error' | 'failure' | null;
}

/** When Preloop posts: off is `enabled: false`; no `mode` means automatic. */
export type PlatformReviewMode = 'off' | 'automatic' | 'manual';

export interface PlatformReviewConfig {
  enabled: boolean;
  /** Posting mode when enabled; absent means automatic. */
  mode?: 'automatic' | 'manual';
  action?: 'comment';
  verdict_actions?: Record<string, ReviewAction> | null;
  status?: PlatformReviewStatusConfig | null;
  /** Which stored tool evidence may be posted. Absent means any. */
  evidence?: 'any' | 'captured' | 'complete';
  /**
   * Projects of the flow Preloop posts for. Absent or null: every project.
   * Only valid while posting is on.
   */
  project_ids?: string[] | null;
}

/** The record the API returns on an execution (`platform_review`). */
export interface PlatformReviewRecord {
  /** The flow's posting mode. */
  mode?: PlatformReviewMode;
  /** How the review reached the pull request; null when not recorded. */
  posted_by?: 'automatic' | 'manual' | 'none' | null;
  /** Which route admitted the run. Absent on records from before this field. */
  source?: 'tracker_event' | 'operator_recovery' | 'restricted_ci' | null;
  /** Who started a recovered review; null for any other source. */
  recovery?: 'operator' | 'automatic' | null;
  status:
    | 'pending'
    | 'publishing'
    | 'posted'
    | 'status_only'
    | 'skipped'
    | 'failed'
    | string;
  reason: string | null;
  head_sha: string | null;
  /**
   * `incomplete`: the reviewer could not finish, and what it found was posted
   * as a comment that says so. It is not a review and never `posted`.
   */
  review: 'posted' | 'incomplete' | 'skipped' | null | string;
  review_id: string | null;
  review_action: string | null;
  review_reason: string | null;
  commit_status: CommitState | null | string;
  status_context: string | null;
  status_reason: string | null;
  posted_at: string | null;
  attempts: number;
  retry_scheduled: boolean;
  /**
   * When the next attempt is due: the end of the evidence settle wait
   * (reason `evidence_settling`), fallback recovery pickup (`awaiting_sweep`),
   * or a scheduled retry. A past value remains visible when overdue.
   */
  due_at?: string | null;
  pull_request_url?: string | null;
  review_url?: string | null;
  commit_url?: string | null;
  tool_evidence?: {
    gateway_requests: number;
    missing_records: number;
    records: number;
    incomplete_records: number;
    masking_only_records: number;
    masking_by_rule: Record<string, number>;
    incomplete_by_reason?: Record<string, number>;
    removed_by_category?: Record<string, number>;
  };
  /**
   * The last read-back comparison that failed. It can stay set when a later
   * attempt fails for another reason while that read is still owed.
   */
  readback_check?: string | null;
}

export const DEFAULT_STATUS_CONTEXT = 'preloop/review';
export const STATUS_CONTEXT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 ._/:-]{0,99}$/;
/** The server's `_VERDICT_RE`: values a verdict enum may hold. */
export const VERDICT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/;
export const COMMIT_STATES: CommitState[] = ['success', 'failure', 'error'];

/**
 * The verdicts a result schema admits, or null when it declares no required
 * string `verdict` with an enum (the server's `verdict_enum`).
 */
export type FindingFieldRole =
  'severity' | 'title' | 'text' | 'location' | 'labelled block';

export interface FindingFieldAppearance {
  field: string;
  appearsAs: FindingFieldRole;
}

const TEXT_FIELDS = new Set([
  'body',
  'description',
  'message',
  'detail',
  'problem',
  'issue',
  'finding',
  'summary',
]);
const LOCATION_FIELDS = new Set(['path', 'file', 'line', 'location', 'where']);

/** How one declared finding field is shown in the posted review. */
export function findingFieldRole(name: string): FindingFieldRole {
  if (name === 'severity') return 'severity';
  if (name === 'title') return 'title';
  if (TEXT_FIELDS.has(name)) return 'text';
  if (LOCATION_FIELDS.has(name)) return 'location';
  return 'labelled block';
}

function isSchemaObject(value: unknown): value is Record<string, any> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/** An object schema, following one allOf, anyOf or oneOf. */
function objectSchema(schema: unknown): Record<string, any> | null {
  if (!isSchemaObject(schema)) return null;
  if (isSchemaObject(schema.properties)) return schema;
  for (const key of ['allOf', 'anyOf', 'oneOf']) {
    const options = schema[key];
    if (!Array.isArray(options)) continue;
    for (const option of options) {
      const found = objectSchema(option);
      if (found) return found;
    }
  }
  return null;
}

function findingsItemSchema(schema: unknown): Record<string, any> | null {
  if (!isSchemaObject(schema)) return null;
  const findings = isSchemaObject(schema.properties)
    ? schema.properties.findings
    : undefined;
  if (!isSchemaObject(findings)) return null;
  const items = findings.items;
  if (Array.isArray(items)) {
    for (const candidate of items) {
      const found = objectSchema(candidate);
      if (found) return found;
    }
    return null;
  }
  return objectSchema(items);
}

/**
 * Finding fields the result schema declares, in schema order, and whether
 * any of them is the finding text. `declared` is false when the schema has
 * no findings object.
 */
export function findingFieldAppearances(schema: unknown): {
  declared: boolean;
  fields: FindingFieldAppearance[];
  hasText: boolean;
} {
  const empty = { declared: false, fields: [], hasText: true };
  const item = findingsItemSchema(schema);
  if (!item) return empty;
  const props = item.properties;
  const fields: FindingFieldAppearance[] = [];
  if (isSchemaObject(props)) {
    for (const field of Object.keys(props)) {
      fields.push({ field, appearsAs: findingFieldRole(field) });
    }
  }
  return {
    declared: true,
    fields,
    hasText: fields.some((field) => field.appearsAs === 'text'),
  };
}

export function verdictEnum(schema: unknown): string[] | null {
  if (!schema || typeof schema !== 'object' || Array.isArray(schema)) {
    return null;
  }
  const doc = schema as Record<string, any>;
  const required = Array.isArray(doc.required) ? doc.required : [];
  const verdict = doc.properties?.verdict;
  if (!required.includes('verdict') || !verdict || typeof verdict !== 'object')
    return null;
  if (verdict.type !== 'string' || !Array.isArray(verdict.enum)) return null;
  const values = verdict.enum.filter(
    (value: unknown): value is string =>
      typeof value === 'string' && VERDICT_PATTERN.test(value)
  );
  if (!values.length || values.length !== verdict.enum.length) return null;
  return values;
}

/** A sensible first state for a verdict, which the operator can change. */
export function suggestedState(verdict: string): CommitState {
  const word = verdict.toLowerCase();
  if (/^(pass|passed|ok|approve|approved|lgtm|success|clean)$/.test(word)) {
    return 'success';
  }
  return 'failure';
}

export interface PrerequisiteCheck {
  id:
    | 'read_only'
    | 'validate_result'
    | 'verdict_enum'
    | 'repositories'
    | 'github_app'
    | 'app_permissions';
  label: string;
  /** True, false, or null when Preloop cannot check it from here. */
  ok: boolean | null;
  /** Why it fails, in words, or what to confirm when it cannot be checked. */
  reason: string;
}

interface TrackerLike {
  id: string;
  name?: string;
  tracker_type?: string;
  auth_type?: string;
}

interface FlowLike {
  git_clone_config?: {
    publication_mode?: string;
    repositories?: { tracker_id?: string; identifier?: string }[];
  } | null;
  result_schema?: unknown;
  validate_result?: boolean | null;
}

/**
 * What the posting needs, as checks the operator can read.
 *
 * `trackers` is the account's tracker list, or null when it could not be
 * loaded (the tracker checks then say so rather than guess).
 */
export function platformReviewPrerequisites(
  flow: FlowLike,
  trackers: TrackerLike[] | null
): PrerequisiteCheck[] {
  const config = flow.git_clone_config || {};
  const schema = flow.result_schema;
  const hasSchema =
    !!schema && typeof schema === 'object' && Object.keys(schema).length > 0;
  const checks: PrerequisiteCheck[] = [];
  checks.push({
    id: 'read_only',
    label: 'The flow is a read-only review',
    ok: config.publication_mode === 'read_only',
    reason:
      config.publication_mode === 'read_only'
        ? ''
        : 'Posting is only available for read-only review flows.',
  });
  checks.push({
    id: 'validate_result',
    label: 'Result validation is on',
    ok: hasSchema && flow.validate_result !== false,
    reason: !hasSchema
      ? 'The flow has no result schema. Add one under Result schema in Edit flow.'
      : flow.validate_result === false
        ? 'Validate result is off. Only a validated result is posted; turn it on in Edit flow.'
        : '',
  });
  const verdicts = hasSchema ? verdictEnum(schema) : null;
  checks.push({
    id: 'verdict_enum',
    label: 'The result schema has a required verdict with fixed values',
    ok: verdicts !== null,
    reason:
      verdicts !== null
        ? ''
        : 'The result schema must list "verdict" under required and declare it as a string with an enum, for example ["pass", "fail"].',
  });
  const repositories = config.repositories || [];
  checks.push({
    id: 'repositories',
    label: 'The flow names its repositories',
    ok: repositories.length > 0,
    reason: repositories.length
      ? ''
      : 'Add at least one repository under Git workspace in Edit flow.',
  });
  if (trackers === null) {
    checks.push({
      id: 'github_app',
      label: 'Every repository is connected through a GitHub App',
      ok: null,
      reason: 'The connections could not be loaded, so this was not checked.',
    });
  } else if (repositories.length) {
    const byId = new Map(
      trackers.map((tracker) => [String(tracker.id), tracker])
    );
    const offending = repositories.find((repository) => {
      const tracker = byId.get(String(repository.tracker_id || ''));
      return (
        !tracker ||
        String(tracker.tracker_type || '').toLowerCase() !== 'github' ||
        String(tracker.auth_type || '').toLowerCase() !== 'github_app'
      );
    });
    const tracker = offending
      ? byId.get(String(offending.tracker_id || ''))
      : undefined;
    checks.push({
      id: 'github_app',
      label: 'Every repository is connected through a GitHub App',
      ok: !offending,
      reason: !offending
        ? ''
        : !tracker
          ? `${offending.identifier || 'A repository'} has no connection Preloop can use.`
          : String(tracker.tracker_type || '').toLowerCase() !== 'github'
            ? `${offending.identifier || 'A repository'} is on ${tracker.tracker_type}. Posting supports GitHub only.`
            : `${offending.identifier || 'A repository'} uses a personal access token. A token cannot be limited to one repository and two permissions; connect it through the GitHub App.`,
    });
  }
  checks.push({
    id: 'app_permissions',
    label: 'The GitHub App may write pull requests and commit statuses',
    ok: null,
    reason:
      'Confirm in GitHub, under the App installation: Pull requests: Read and write, and Commit statuses: Read and write (statuses only when a commit status is set). Preloop sees a missing permission only when it posts.',
  });
  return checks;
}

/** True when every check that can be made passed. */
export function prerequisitesMet(checks: PrerequisiteCheck[]): boolean {
  return checks.every((check) => check.ok !== false);
}

/** Plain-language reasons for the stable codes the server records. */
const REASONS: Record<string, string> = {
  head_moved:
    'The pull request moved to a newer commit after the review, so no review was posted on it. The status is on the reviewed commit.',
  base_moved:
    'The pull request was retargeted onto another branch, so no review was posted. The status is on the reviewed commit.',
  pull_request_closed: 'The pull request was closed or merged before posting.',
  statuses_permission_missing:
    'The GitHub App may not write commit statuses. Grant Commit statuses: Read and write on the App installation, then publish again.',
  not_configured: 'The flow sets no commit status.',
  provider_unavailable:
    'GitHub was unavailable or rate limited. Preloop retries on its own.',
  provider_rejected: 'GitHub refused the request.',
  provider_denied:
    'GitHub denied the request. Check the App installation and its permissions.',
  readback_pending:
    'GitHub had not shown the review or status yet. Preloop reads it again and does not post a second time.',
  readback_mismatch:
    'What GitHub holds differs from what was sent. Publish again to repair the record when GitHub matches; a real difference stays failed.',
  lease_unavailable:
    'Preloop could not get a GitHub App token for the repository.',
  lease_refused:
    'GitHub refused a token for the repository with the permissions posting needs.',
  platform_review_disabled: 'Posting was turned off on the flow.',
  project_not_in_posting_scope:
    'Preloop does not post for this repository of the flow.',
  verdict_unmapped: 'The verdict has no commit status state on the flow.',
  run_not_succeeded: 'The run did not succeed, so no verdict was posted.',
  result_not_valid:
    'The result did not pass the result schema, so nothing was posted.',
  admission_revoked: 'The run is no longer admitted to the flow.',
  installation_suspended: 'The GitHub App installation is suspended.',
  binding_changed:
    'The pull request no longer matches the one the run was started for.',
  binding_invalid: 'The run has no usable pull request binding.',
  no_review_binding: 'This run has no review binding.',
  tracker_unsupported:
    'The repository is not connected through a GitHub App, so nothing can be posted.',
  configuration_invalid: "The flow's posting settings are not valid.",
  attempt_interrupted:
    'The attempt was interrupted. Preloop retries on its own.',
  execution_not_finished: 'The run has not finished yet.',
  evidence_incomplete:
    'The stored tool evidence is not complete enough for this flow to post a review.',
  evidence_settling:
    'Waiting for tool evidence from the last model request to finish recording before posting.',
  awaiting_sweep:
    'Waiting for automatic recovery to pick up the finished review.',
  manual_publish_required:
    'This flow uses manual posting. Publish the review when ready.',
  explicit_publish_required:
    'This run is outside automatic recovery. Publish the review explicitly.',
  evidence_pending:
    'Tool evidence for the last model request may still be recording. Retry in a moment.',
  request_not_allowed: 'Preloop refused a request outside what posting may do.',
  internal_error: 'Posting failed inside Preloop.',
};

export function reasonText(code: string | null | undefined): string {
  if (!code) return '';
  return REASONS[code] ?? code.replace(/_/g, ' ');
}

export interface PublicationSummary {
  label: string;
  variant: 'neutral' | 'success' | 'warning' | 'danger';
  detail: string;
}

/** True when the publication ended with a comment marked as incomplete. */
function postedAsIncomplete(record: PlatformReviewRecord): boolean {
  return (
    record.review === 'incomplete' &&
    ['status_only', 'skipped'].includes(record.status)
  );
}

/** One chip and one sentence for a publication record. */
export function publicationSummary(
  record: PlatformReviewRecord
): PublicationSummary {
  if (postedAsIncomplete(record)) {
    return {
      label: 'Posted as incomplete',
      variant: 'warning',
      detail:
        'The reviewer could not finish. What it found is on the pull request, marked as incomplete. It does not count as a review.',
    };
  }
  switch (record.status) {
    case 'pending':
      return {
        label: 'Not posted yet',
        variant: 'neutral',
        detail: record.reason
          ? reasonText(record.reason) +
            (record.reason === 'awaiting_sweep' && record.due_at
              ? ` Fallback pickup due: ${new Date(record.due_at).toLocaleString()}.`
              : '')
          : 'Preloop posts when the run finishes.',
      };
    case 'publishing':
      return {
        label: 'Posting',
        variant: 'neutral',
        detail: 'Preloop is posting to GitHub now.',
      };
    case 'posted':
      return {
        label: 'Posted',
        variant: 'success',
        detail:
          record.review === 'skipped' && record.review_reason
            ? reasonText(record.review_reason)
            : '',
      };
    case 'status_only':
      // A commit status was set and, by rule, no review was posted.
      return {
        label:
          record.reason === 'head_moved'
            ? 'Status only: head moved'
            : 'Status only, no review',
        variant: 'warning',
        detail: reasonText(record.reason),
      };
    case 'skipped':
      return {
        label:
          record.reason === 'head_moved' ? 'Skipped: head moved' : 'Skipped',
        variant: 'neutral',
        detail: reasonText(record.reason),
      };
    case 'failed':
      return {
        label: 'Failed',
        variant: 'danger',
        detail: [reasonText(record.reason), record.readback_check]
          .filter((part) => part)
          .join(' '),
      };
    default:
      return {
        label: String(record.status || 'Unknown'),
        variant: 'neutral',
        detail: reasonText(record.reason),
      };
  }
}

/** True when a publish call could change something. */
export function canPublishAgain(record: PlatformReviewRecord): boolean {
  // `posted` and `status_only` are final: the server changes nothing for them.
  // Neither does it for a comment marked as incomplete.
  return (
    !postedAsIncomplete(record) &&
    !['publishing', 'posted', 'status_only'].includes(record.status)
  );
}

/** The posting mode a stored block means. */
export function platformReviewMode(
  block: PlatformReviewConfig | null | undefined
): PlatformReviewMode {
  if (!block || block.enabled !== true) return 'off';
  return block.mode === 'manual' ? 'manual' : 'automatic';
}
