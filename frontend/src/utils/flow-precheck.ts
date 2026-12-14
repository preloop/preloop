/**
 * The flow pre-check (#2541) as the console reads and writes it.
 *
 * A pre-check is a list of declarative checks the server evaluates before a
 * flow run starts. It decides run, skip or fail; a skip records one SKIPPED
 * execution and consecutive skips with the same reason fold into that row
 * with a count. The form, the executions lists, the execution page and the
 * "Evaluate now" result all describe the same decision document, so the
 * words for it live here once.
 */

import {
  governorDetailOf,
  governorHeldLine,
  governorMeasureText,
  shortTime,
} from './flow-governor';

export const PRECHECK_CHECK_TYPES = [
  'open_pull_requests',
  'default_branch_ci',
  'failed_ci_runs',
  'issues',
  'ci_queue',
] as const;

export type PrecheckCheckType = (typeof PRECHECK_CHECK_TYPES)[number];

export const PRECHECK_CHECK_TYPE_LABELS: Record<PrecheckCheckType, string> = {
  open_pull_requests: 'Open pull requests',
  default_branch_ci: 'Default branch CI',
  failed_ci_runs: 'Failed CI runs',
  issues: 'Issues',
  ci_queue: 'CI queue',
};

export const PRECHECK_TRIGGER_KINDS = ['schedule', 'event', 'manual'] as const;
export type PrecheckTriggerKind = (typeof PRECHECK_TRIGGER_KINDS)[number];

export const PRECHECK_TRIGGER_KIND_LABELS: Record<PrecheckTriggerKind, string> =
  {
    schedule: 'Scheduled ticks',
    event: 'Events',
    manual: 'Manual runs',
  };

export const PULL_REQUEST_NEEDS = [
  'failing_checks',
  'merge_conflict',
  'unresolved_review_threads',
  'changes_requested',
] as const;

export const PULL_REQUEST_NEED_LABELS: Record<
  (typeof PULL_REQUEST_NEEDS)[number],
  string
> = {
  failing_checks: 'Failing checks',
  merge_conflict: 'Merge conflict',
  unresolved_review_threads: 'Unresolved review threads',
  changes_requested: 'Changes requested',
};

/** Most checks one pre-check may hold (server: MAX_PRECHECK_CHECKS). */
export const MAX_PRECHECK_CHECKS = 8;
/** Largest `max_items` and `min_count` (server: MAX_PRECHECK_MAX_ITEMS). */
export const MAX_PRECHECK_ITEMS = 50;
/** Largest hours value (server: MAX_PRECHECK_HOURS, one year). */
export const MAX_PRECHECK_HOURS = 24 * 365;
/** Largest `max_queued` of a ci_queue check (server). */
export const MAX_PRECHECK_QUEUED = 100;
/** Largest `max_oldest_minutes` of a ci_queue check (server: one week). */
export const MAX_PRECHECK_OLDEST_MINUTES = 10080;

/** Optional whole number from 1 to `max`. */
function boundedError(
  label: string,
  value: unknown,
  max: number
): string | null {
  if (value === undefined || value === null) return null;
  const n = Number(value);
  if (!Number.isInteger(n) || n < 1 || n > max) {
    return `${label} must be a whole number from 1 to ${max}.`;
  }
  return null;
}

/** The server's `Hours` type: above 0, at most a year. */
function hoursError(label: string, value: unknown): string | null {
  if (value === undefined || value === null) return null;
  const hours = Number(value);
  if (!Number.isFinite(hours) || hours <= 0 || hours > MAX_PRECHECK_HOURS) {
    return `${label} must be more than 0 and at most ${MAX_PRECHECK_HOURS} hours.`;
  }
  return null;
}

/** `min_count` and `max_items`: whole numbers from 1 to MAX_PRECHECK_ITEMS. */
function countError(label: string, value: unknown): string | null {
  if (value === undefined || value === null) return null;
  const count = Number(value);
  if (!Number.isInteger(count) || count < 1 || count > MAX_PRECHECK_ITEMS) {
    return `${label} must be a whole number from 1 to ${MAX_PRECHECK_ITEMS}.`;
  }
  return null;
}

/** One check as stored. Keys the form does not render are kept as they are. */
export interface PrecheckCheck {
  id: string;
  type: PrecheckCheckType | string;
  [key: string]: unknown;
}

/** `flow.precheck` as stored. */
export interface FlowPrecheck {
  version?: number;
  applies_to?: string[];
  run_if?: 'any' | 'all';
  on_error?: 'fail' | 'run';
  max_skip_hours?: number | null;
  skip_unchanged?: boolean;
  /** Whether the account governor (#2542) may hold this flow. */
  governor?: 'obey' | 'exempt';
  checks: PrecheckCheck[];
  [key: string]: unknown;
}

/** One matched item as a check reports it. */
export interface PrecheckItem {
  number?: number | string | null;
  id?: string | number | null;
  url?: string | null;
  title?: string | null;
  name?: string | null;
  author?: string | null;
  reasons?: string[] | null;
  [key: string]: unknown;
}

/** One check's entry in the decision document. */
export interface PrecheckCheckResult {
  type?: string;
  matched?: boolean;
  count?: number;
  truncated?: boolean;
  summary?: string;
  items?: PrecheckItem[];
}

/** The decision document at `trigger_event.payload.precheck`. */
export interface PrecheckDocument {
  decision?: 'run' | 'skip' | 'fail' | string;
  reason?: string | null;
  run_if?: 'any' | 'all' | string;
  forced?: boolean;
  evaluated_at?: string;
  checks?: Record<string, PrecheckCheckResult>;
  precheck_error?: { check?: string | null; cause?: string | null } | null;
  skip_count?: number;
  first_skipped_at?: string;
  last_skipped_at?: string;
  disabled?: boolean;
  /**
   * The hold detail on a held run; the flow's "obey" / "exempt" setting on
   * any other decision.
   */
  governor?: unknown;
  [key: string]: unknown;
}

/** The dry-run endpoint's answer. Nothing was recorded. */
export interface PrecheckEvaluation {
  action: 'run' | 'skip' | 'fail' | string;
  summary: string;
  reason?: string | null;
  failure_category?: string | null;
  error_message?: string | null;
  document: PrecheckDocument;
}

/** The skip facts a list row carries (projected by the list endpoint). */
export interface PrecheckListRow {
  status?: string | null;
  start_time?: string | null;
  end_time?: string | null;
  precheck_reason?: string | null;
  precheck_skip_count?: number | null;
  precheck_first_skipped_at?: string | null;
  precheck_last_skipped_at?: string | null;
  precheck_summary?: string | null;
}

const ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,39}$/;

/** A pre-check with one check, as "Add pre-check" starts it. */
export function defaultPrecheck(): FlowPrecheck {
  return {
    version: 1,
    applies_to: ['schedule'],
    run_if: 'any',
    on_error: 'fail',
    skip_unchanged: false,
    checks: [newPrecheckCheck('open_pull_requests', [])],
  };
}

/**
 * A fresh check of a type, with an id no other check uses.
 *
 * Only the keys every check has are set; the server fills its defaults for
 * the rest, so a check saved untouched means what the docs say it means.
 */
export function newPrecheckCheck(
  type: PrecheckCheckType,
  existing: PrecheckCheck[]
): PrecheckCheck {
  const taken = new Set(existing.map((check) => check.id));
  let id: string = type;
  for (let n = 2; taken.has(id); n += 1) id = `${type}_${n}`;
  return { id, type };
}

/**
 * The same check under another type.
 *
 * The keys every check has survive; the old type's own keys are dropped,
 * because the server refuses a key the new type does not know.
 */
export function changePrecheckCheckType(
  check: PrecheckCheck,
  type: PrecheckCheckType
): PrecheckCheck {
  const next: PrecheckCheck = { id: check.id, type };
  // The server refuses `min_count` on a ci_queue check.
  const shared =
    type === 'ci_queue'
      ? ['repositories', 'max_items']
      : ['repositories', 'min_count', 'max_items'];
  for (const key of shared) {
    if (check[key] !== undefined) next[key] = check[key];
  }
  if (type === 'ci_queue') {
    next.max_queued = 20;
    next.max_oldest_minutes = 30;
  }
  return next;
}

/** "a, b ,c" as the list the server wants, empty entries dropped. */
export function parseNameList(value: string): string[] {
  return value
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
}

/** The first problem with a draft, in words, or null when it can be sent. */
export function precheckDraftError(precheck: FlowPrecheck): string | null {
  const checks = precheck.checks || [];
  if (!checks.length && precheck.governor !== 'obey') {
    return 'Add at least one check, obey the account governor, or remove the pre-check.';
  }
  if (checks.length > MAX_PRECHECK_CHECKS) {
    return `A pre-check holds at most ${MAX_PRECHECK_CHECKS} checks.`;
  }
  const seen = new Set<string>();
  for (const check of checks) {
    if (!ID_PATTERN.test(check.id || '')) {
      return `Check name "${check.id || ''}" must start with a lower-case letter or digit and use only a-z, 0-9, "-" and "_" (40 characters at most).`;
    }
    if (seen.has(check.id)) return `Two checks are named "${check.id}".`;
    seen.add(check.id);
    const since = check.since as { hours?: unknown } | string | undefined;
    const exclude = check.exclude as
      { claim_max_age_hours?: unknown } | undefined;
    const rangeError =
      hoursError(`${check.id}: idle hours`, check.idle_hours) ||
      hoursError(
        `${check.id}: since hours`,
        since && typeof since === 'object' ? (since.hours ?? null) : null
      ) ||
      hoursError(
        `${check.id}: claim age`,
        exclude && typeof exclude === 'object'
          ? (exclude.claim_max_age_hours ?? null)
          : null
      ) ||
      countError(`${check.id}: minimum count`, check.min_count) ||
      countError(`${check.id}: most items`, check.max_items);
    if (rangeError) return rangeError;
    if (check.type === 'ci_queue') {
      if (check.min_count !== undefined && check.min_count !== null) {
        return `${check.id}: a CI queue check takes no minimum count.`;
      }
      const queued = check.max_queued;
      const oldest = check.max_oldest_minutes;
      if (
        (queued === undefined || queued === null) &&
        (oldest === undefined || oldest === null)
      ) {
        return `${check.id}: set a queued run limit, an oldest run limit, or both.`;
      }
      const limitError =
        boundedError(`${check.id}: queued runs`, queued, MAX_PRECHECK_QUEUED) ||
        boundedError(
          `${check.id}: oldest run minutes`,
          oldest,
          MAX_PRECHECK_OLDEST_MINUTES
        );
      if (limitError) return limitError;
    }
  }
  const skipHoursError = hoursError(
    'Run anyway after',
    precheck.max_skip_hours
  );
  if (skipHoursError) return skipHoursError;
  if (!(precheck.applies_to || ['schedule']).length) {
    return 'Choose at least one kind of run the pre-check applies to.';
  }
  return null;
}

/** "Nothing to do" for `nothing_to_do`; unknown reasons read as themselves. */
export function precheckReasonLabel(reason: string | null | undefined): string {
  switch ((reason || '').trim()) {
    case 'nothing_to_do':
      return 'nothing to do';
    case 'unchanged':
      return 'unchanged since the last run';
    case 'held':
      return 'held';
    case '':
      return '';
    default:
      return String(reason).replace(/_/g, ' ');
  }
}

/** "Would run" / "Would skip" / "Would fail" as a chip label and tone. */
export function precheckDecisionLabel(
  decision: string | null | undefined,
  dryRun = false
): string {
  const value = (decision || '').toLowerCase();
  const word =
    value === 'run'
      ? 'run'
      : value === 'skip'
        ? 'skip'
        : value === 'fail'
          ? 'fail'
          : value || 'unknown';
  if (dryRun) return `Would ${word}`;
  if (word === 'run') return 'Ran';
  if (word === 'skip') return 'Skipped';
  if (word === 'fail') return 'Failed';
  return word.charAt(0).toUpperCase() + word.slice(1);
}

/**
 * Chip tone for a decision. A skip and a run are states, not outcomes, so
 * they stay neutral; only a pre-check that failed is red (DESIGN.md Chips).
 */
export function precheckDecisionVariant(
  decision: string | null | undefined
): 'neutral' | 'danger' {
  return (decision || '').toLowerCase() === 'fail' ? 'danger' : 'neutral';
}

function checkIds(document: PrecheckDocument, matched: boolean): string[] {
  return Object.entries(document.checks || {})
    .filter(([, result]) => Boolean(result?.matched) === matched)
    .map(([id]) => id);
}

/**
 * The rule that decided, in one sentence.
 *
 * The decision document records the inputs (run_if, each check's match,
 * forced, the skip reason, the error) rather than the rule, so this reads
 * them back in the engine's own order: an error first, then a forced run,
 * then `skip_unchanged`, then `run_if`.
 */
export function precheckDecidingRule(document: PrecheckDocument): string {
  const decision = (document.decision || '').toLowerCase();
  const runIf = document.run_if === 'all' ? 'all' : 'any';
  const error = document.precheck_error;
  if (error) {
    const where = error.check ? `Check "${error.check}"` : 'The pre-check';
    const cause = error.cause ? ` (${error.cause.replace(/_/g, ' ')})` : '';
    return decision === 'run'
      ? `${where} could not be read${cause}; on_error: run started the run anyway.`
      : `${where} could not be read${cause}; on_error: fail ended the run.`;
  }
  if (decision === 'run' && document.forced) {
    return 'max_skip_hours: the last real run was too long ago, so the run was forced.';
  }
  if (decision === 'skip' && document.reason === 'unchanged') {
    return 'skip_unchanged: the matched items are the same as the last successful run.';
  }
  if (decision === 'skip' && document.reason === 'held') {
    const detail = governorDetailOf(document.governor);
    const rule = detail?.held_by ? `rule ${detail.held_by}` : 'its policy';
    const measure = governorMeasureText(detail);
    return `the account governor: ${rule} held the run${measure ? ` (${measure})` : ''}.`;
  }
  const matched = checkIds(document, true);
  const unmatched = checkIds(document, false);
  if (decision === 'run') {
    return runIf === 'all'
      ? 'run_if: all, and every check matched.'
      : `run_if: any, and ${matched.join(', ') || 'a check'} matched.`;
  }
  if (decision === 'skip') {
    return runIf === 'all'
      ? `run_if: all, and ${unmatched.join(', ') || 'a check'} did not match.`
      : 'run_if: any, and no check matched.';
  }
  return '';
}

/**
 * The folded skip row in one line: "Skipped 22 times since 08:00: nothing to
 * do". A single skip reads "Skipped: nothing to do". Empty for a row that
 * is not a skip.
 */
export function precheckSkipLine(row: PrecheckListRow): string {
  if ((row.status || '').toUpperCase() !== 'SKIPPED') return '';
  if ((row.precheck_reason || '').trim() === 'held') {
    return governorHeldLine({
      summary: row.precheck_summary,
      since: row.precheck_first_skipped_at || row.start_time,
    });
  }
  const count = Math.max(1, Number(row.precheck_skip_count) || 1);
  const reason = precheckReasonLabel(row.precheck_reason);
  const since = shortTime(row.precheck_first_skipped_at || row.start_time);
  const head =
    count > 1
      ? `Skipped ${count.toLocaleString()} times${since ? ` since ${since}` : ''}`
      : 'Skipped';
  return reason ? `${head}: ${reason}` : head;
}

/** The item's link text: "#101 Fix login redirect" or its name. */
export function precheckItemLabel(item: PrecheckItem): string {
  const ref =
    item.number !== undefined && item.number !== null ? `#${item.number}` : '';
  const title = (item.title || item.name || '').toString().trim();
  return [ref, title].filter(Boolean).join(' ') || String(item.id ?? 'item');
}
