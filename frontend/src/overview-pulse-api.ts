/**
 * `GET /overview/pulse`: Fleet activity, Delivery and the period half of
 * Compliance, for the page range, in the Usage chart's buckets.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';
import type { UsageSeriesGranularity } from './utils/usage-projection';

export type OutputKind =
  'pull_request' | 'merge_request' | 'issue' | 'artifact';

export interface PulseOutput {
  kind: OutputKind;
  subject: string;
  /** What happened in the window, oldest first, joined by "+". */
  action: string;
  at: string;
  agent: string | null;
  url: string | null;
  session_id: string | null;
}

export interface OverviewPulse {
  since: string;
  until: string;
  granularity: UsageSeriesGranularity;
  buckets: string[];
  activity: {
    activity: number[];
    errors: number[];
    activity_total: number;
    errors_total: number;
  };
  delivery: {
    total: number;
    pull_requests: number;
    merge_requests: number;
    issues: number;
    artifacts: number;
    buckets: number[];
    /** Outputs a tool call produced; those calls are in `activity` too. */
    call_buckets?: number[];
    items: PulseOutput[];
    truncated: boolean;
  };
  governance: { policy_blocks: number; redactions: number };
}

export async function getOverviewPulse(
  params: { startDate: string; endDate: string; granularity: string },
  signal?: AbortSignal
): Promise<OverviewPulse> {
  const query = new URLSearchParams({
    start_date: params.startDate,
    end_date: params.endDate,
    granularity: params.granularity,
  });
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
  };
  const parts = action
    .split('+')
    .map((part) => words[part] ?? part.replace(/_/g, ' '));
  const text = [...new Set(parts)].join(', ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
