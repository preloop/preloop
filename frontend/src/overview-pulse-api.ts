/**
 * `GET /overview/pulse`: Fleet activity, Delivery and the period half of
 * Compliance, for the page range, in the Usage chart's buckets.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';
import type { UsageSeriesGranularity } from './utils/usage-projection';

export type OutputKind =
  'pull_request' | 'merge_request' | 'issue' | 'artifact' | 'outcome';

/** The kinds Preloop counts without an outcome definition. */
export type BuiltinOutputKind = Exclude<OutputKind, 'outcome'>;

/** Estimated spend per output, from the sessions and runs behind them. */
export interface PulseCost {
  /** Mean USD share of the outputs whose spend is known; null with none. */
  per_outcome_usd: number | null;
  attributed: number;
  total: number;
}

/** Distinct outputs of one account-defined outcome in the window. */
export interface PulseOutcomeCount {
  definition_id: string;
  name: string;
  unit_label: string;
  count: number;
  value: { amount: string; currency: string } | null;
  cost: PulseCost;
}

export interface PulseOutput {
  kind: OutputKind;
  subject: string;
  /** What happened in the window, oldest first, joined by "+". */
  action: string;
  at: string;
  agent: string | null;
  url: string | null;
  session_id: string | null;
  /** The outcome definition met (`kind === 'outcome'` only). */
  definition_id?: string | null;
  /** Reported by the agent with no approval behind the report. */
  self_reported?: boolean;
}

/** What Fleet activity counts, from the server, for the Audit link. */
export interface PulseDefinition {
  event_type: string;
  error_statuses: string[];
  ran_statuses: string[];
  work_tools: string[];
}

/** Distinct outputs of a window, in total and per kind. */
export interface PulseDeliveryCounts {
  total: number;
  pull_requests: number;
  merge_requests: number;
  issues: number;
  artifacts: number;
  truncated?: boolean;
}

export interface OverviewPulse {
  since: string;
  until: string;
  granularity: UsageSeriesGranularity;
  buckets: string[];
  /**
   * Tool calls per bucket in three disjoint series: errors (failed or
   * refused), work (a work tool that ran) and every other call.
   */
  activity: {
    activity: number[];
    errors: number[];
    work?: number[];
    activity_total: number;
    errors_total: number;
    work_total?: number;
    definition?: PulseDefinition | null;
  };
  delivery: PulseDeliveryCounts & {
    buckets: number[];
    /** Outputs a tool call produced; those calls are in `activity` too. */
    call_buckets?: number[];
    items: PulseOutput[];
    truncated: boolean;
    /** The previous window's counts, when the request named one. */
    prior?: PulseDeliveryCounts | null;
    /** Account-defined outcomes with outputs; absent on an older server. */
    outcomes?: PulseOutcomeCount[];
    kind_costs?: Partial<Record<BuiltinOutputKind, PulseCost>>;
    cost?: PulseCost | null;
  };
  governance: { policy_blocks: number; redactions: number };
}

export async function getOverviewPulse(
  params: {
    startDate: string;
    endDate: string;
    granularity: string;
    /** The Usage card's previous window, for the Delivery delta. */
    priorStartDate?: string | null;
    priorEndDate?: string | null;
  },
  signal?: AbortSignal
): Promise<OverviewPulse> {
  const query = new URLSearchParams({
    start_date: params.startDate,
    end_date: params.endDate,
    granularity: params.granularity,
  });
  if (params.priorStartDate && params.priorEndDate) {
    query.set('prior_start_date', params.priorStartDate);
    query.set('prior_end_date', params.priorEndDate);
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/overview/pulse?${query}`,
    { signal }
  );
  if (!response.ok) {
    throw new Error(`Overview pulse unavailable (${response.status})`);
  }
  const body = await response.json();
  // A body without the three sections is not a pulse; treat it as a failed
  // read so no card shows a zero it never measured.
  if (!body?.activity || !body?.delivery || !body?.governance) {
    throw new Error('Overview pulse unavailable (unexpected response)');
  }
  return body as OverviewPulse;
}

/** Display name of an output kind, singular or plural. */
export function outputKindLabel(kind: OutputKind, count = 1): string {
  const one = count === 1;
  switch (kind) {
    case 'pull_request':
      return one ? 'PR' : 'PRs';
    case 'merge_request':
      return one ? 'MR' : 'MRs';
    case 'issue':
      return one ? 'issue' : 'issues';
    case 'outcome':
      return one ? 'outcome' : 'outcomes';
    default:
      return one ? 'artifact' : 'artifacts';
  }
}

/** "Opened, merged" from "opened+merged". */
export function outputActionLabel(action: string): string {
  const words: Record<string, string> = {
    opened: 'opened',
    merged: 'merged',
    issue_opened: 'created',
    issue_updated: 'updated',
    published: 'published',
    delivered: 'delivered',
    reported: 'reported',
  };
  const parts = action
    .split('+')
    .map((part) => words[part] ?? part.replace(/_/g, ' '));
  const text = [...new Set(parts)].join(', ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
