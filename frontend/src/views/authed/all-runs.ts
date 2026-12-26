/**
 * Every run across flows, newest first, from the paged list read the older
 * runs page uses (`GET /flows/executions`). No grouping and no aggregate: one
 * page of rows and one count.
 *
 * That read filters by status, flow, text, start and skipped. What it cannot
 * filter by is named here, so the page can say so instead of ignoring it.
 */
import { getFlowExecutionsPage } from '../../api';
import type { CursorList, RunOutcome, RunRow } from '../../run-groups-api';
import type { ListColumn } from '../../table';
import {
  flowExecutionStatusQuery,
  type FlowExecutionStatus,
} from '../../utils/list-filters';
import {
  failureCategoryChipLabel,
  runCause,
} from '../../utils/failure-category';
import { visibleExecution } from './execution-cost';

/** Raw statuses per outcome, as RUN_OUTCOME_STATUSES on the server. */
const OUTCOME_STATUSES: Record<RunOutcome, readonly string[]> = {
  waiting: ['PENDING', 'INITIALIZING', 'WAITING_FOR_HUMAN'],
  running: ['RUNNING', 'STARTING', 'RESUMING'],
  succeeded: ['SUCCEEDED', 'COMPLETED'],
  failed: ['FAILED', 'TIMEOUT', 'TIMED_OUT', 'ERROR', 'ABORTED'],
  cancelled: ['STOPPED', 'CANCELLED', 'CANCELED'],
  skipped: ['SKIPPED'],
};
const STOPPABLE = ['PENDING', 'INITIALIZING', 'STARTING', 'RUNNING'];

export interface AllRunsFilters {
  search: string;
  flow: string;
  outcomes: readonly RunOutcome[];
  exact: FlowExecutionStatus;
  skipped: boolean;
  startedAfter?: string;
}

function outcomeOf(status: string): RunOutcome {
  const raw = status.toUpperCase();
  for (const [outcome, values] of Object.entries(OUTCOME_STATUSES))
    if (values.includes(raw)) return outcome as RunOutcome;
  return 'waiting';
}

/** Only http(s) links leave the page, as in the grouped read. */
function httpUrl(value: unknown): string | null {
  if (typeof value !== 'string' || /[\s\\]/.test(value)) return null;
  try {
    const url = new URL(value);
    return /^https?:$/.test(url.protocol) && !url.username ? value : null;
  } catch {
    return null;
  }
}

/** One list row in the shape the grouped rows already render. */
export function toRunRow(
  raw: Record<string, any>,
  costVisible: boolean,
  mayExecute: boolean
): RunRow {
  const row = visibleExecution(raw, costVisible) as Record<string, any>;
  const outcome = outcomeOf(String(row.status));
  const runner = row.runner ?? undefined;
  const finished = !['waiting', 'running'].includes(outcome);
  return {
    ...row,
    id: row.id,
    flow_id: row.flow_id,
    flow_name: row.flow_name || 'Flow',
    status: row.status,
    outcome,
    failure_category: row.failure_category ?? null,
    cause_label:
      outcome === 'failed'
        ? runCause(row)
          ? failureCategoryChipLabel(runCause(row))
          : 'Cause unknown'
        : null,
    start_time: row.start_time ?? null,
    end_time: row.end_time ?? null,
    subject: row.trigger_subject ?? null,
    subject_url: httpUrl(row.trigger_subject_url),
    trigger_subject_ci_url: httpUrl(row.trigger_subject_ci_url),
    estimated_cost_usd: row.token_usage
      ? (row.estimated_cost ?? null)
      : row.estimated_cost || null,
    runner_name:
      runner && runner.kind !== 'unknown' ? (runner.name ?? null) : null,
    runner,
    waiting_for_owner: row.error_message === 'Waiting for runner owner',
    can_stop: mayExecute && STOPPABLE.includes(row.status),
    // The retry itself is reviewed and decided by the server.
    can_retry:
      mayExecute &&
      finished &&
      !row.park_resume_of &&
      ((row.retry_kind === 'ordinary' && !row.resume_of) ||
        row.retry_kind === 'manual_repair'),
  } as RunRow;
}

function query(filters: AllRunsFilters) {
  const statuses =
    flowExecutionStatusQuery(filters.exact) ??
    (filters.outcomes.length
      ? filters.outcomes.flatMap((outcome) => [...OUTCOME_STATUSES[outcome]])
      : undefined);
  return {
    status: statuses,
    excludeStatus:
      filters.skipped || statuses?.includes('SKIPPED')
        ? undefined
        : ['SKIPPED'],
    flowId: filters.flow || undefined,
    search: filters.search.trim() || undefined,
    startedAfter: filters.startedAfter,
  };
}

/** One page of runs. The cursor is the offset of the next page. */
export async function readAllRuns(
  filters: AllRunsFilters,
  access: { cost: boolean; execute: boolean },
  cursor: string | null,
  limit: number,
  signal: AbortSignal
): Promise<CursorList<RunRow>> {
  const skip = Number(cursor ?? 0);
  // One extra row says whether there is another page without a count.
  const { rows } = await getFlowExecutionsPage({
    ...query(filters),
    part: 'page',
    skip,
    limit: limit + 1,
    signal,
  });
  return {
    items: rows
      .slice(0, limit)
      .map((row) => toRunRow(row, access.cost, access.execute)),
    next_cursor: rows.length > limit ? String(skip + limit) : null,
  };
}

export async function countAllRuns(
  filters: AllRunsFilters,
  signal: AbortSignal
): Promise<number> {
  const { total } = await getFlowExecutionsPage({
    ...query(filters),
    part: 'count',
    limit: 1,
    signal,
  });
  if (total === null) throw new Error('No count');
  return total;
}

/**
 * Order the loaded rows by a column. The read itself is always newest first,
 * so any other order covers only what is loaded, and the page says that.
 */
export function sortLoadedRuns(
  rows: readonly RunRow[],
  sort: string,
  columns: readonly ListColumn<RunRow>[]
): RunRow[] {
  if (sort === '-started') return [...rows];
  const id = sort.split(',')[0].replace(/^-/, '');
  const sign = sort.startsWith('-') ? -1 : 1;
  const column = columns.find((entry) => entry.id === id);
  if (!column) return [...rows];
  const valueOf = (row: RunRow): unknown => {
    if (id !== 'duration') return column.value?.(row) ?? null;
    if (!row.start_time) return null;
    const end = row.end_time ? Date.parse(row.end_time) : Date.now();
    return end - Date.parse(row.start_time);
  };
  return [...rows].sort((a, b) => {
    const left = valueOf(a);
    const right = valueOf(b);
    if (left === null || right === null)
      return left === right ? 0 : left === null ? 1 : -1;
    return typeof left === 'number' && typeof right === 'number'
      ? sign * (left - right)
      : sign * String(left).localeCompare(String(right));
  });
}
