import { html, nothing } from 'lit';
import { consoleHref } from './console-route-aliases';
import { formatUsd, read } from './spend-api';

export interface Average {
  mean: number | null;
  median: number | null;
  p90: number | null;
  counted: number;
  of: number;
  subtotal: number | null;
  reason?: string;
  left_out: Record<string, number>;
  attempts?: number;
  attempts_amount?: number | null;
  no_review?: { attempts: number; amount: number | null };
  /** Attempts that may have posted, but whose review cannot be matched. */
  unknown?: { attempts: number; amount: number | null };
}
type Part = { amount: number | null; count: number; status?: string };
type Cover = { requests: number; api_equivalent: number | null };
export type Coverage = {
  sessions?: string;
  counted_since?: string;
  backfilling?: boolean;
  covered?: Cover;
};
export interface CostSummary extends Coverage {
  per_pull_request: Average;
  per_review: Average;
  open: Part;
  closed: Part;
}
export interface PullRow extends Coverage {
  key: string;
  url: string;
  repository: string;
  number: string;
  title?: string;
  state: string;
  amount: number | null;
  status: string;
  share: number | null;
  unpriced_requests: number;
}
export interface PullPage extends Coverage {
  rows: PullRow[];
  total: number;
  no_pull_request: Part & { share: number | null };
}
export interface PullDetail extends PullRow {
  is_review: boolean;
  amount_in_window?: number | null;
  older_sessions?: boolean;
  parts: Record<'review' | 'runs' | 'sessions', Part>;
  contributors: {
    kind: string;
    id: string;
    flow?: string;
    href?: string;
    amount: number | null;
    posted?: boolean;
    share?: number;
    shared_with?: string[];
    status?: string;
  }[];
  contributors_more: number;
}
export const usd = (v?: number | null) => (v == null ? '—' : formatUsd(v));
export const estimated = (v?: number | null) =>
  v == null ? 'Unpriced' : usd(v) + ' est.';
/** The estimate as the end of a sentence: "est." already carries the stop. */
const estimatedStop = (v?: number | null) => estimated(v).replace(/\.?$/, '.');
export function partCost(p: Part) {
  return !p.count
    ? '—'
    : (p.status === 'Partial' ? 'At least ' : '') + estimated(p.amount);
}
export function exclusions(a: Average) {
  const labels: Record<string, string> = {
    partial: 'partial',
    subscription_only: 'covered by subscription only',
    unpriced: 'unpriced',
    unmetered: 'not metered',
  };
  const left = Object.entries(a.left_out ?? {})
    .filter(([, n]) => n)
    .map(([k, n]) => n + ' ' + labels[k]);
  return left.length ? `${a.of - a.counted} left out: ${left.join(', ')}.` : '';
}
export function subtotal(a: Average, unit: string) {
  if (!a.of) return `No ${unit} with agent work in this period.`;
  return `No average${a.reason === 'too_few' ? ' yet' : ''}: ${a.counted} of ${a.of} ${unit} are priced.${a.reason === 'low_coverage' ? ' At least 80% must be priced.' : a.reason === 'too_few' ? ' At least five must be priced.' : ''}${a.subtotal == null ? '' : ' Known total ' + estimatedStop(a.subtotal)}`;
}
export function caveats(v: Coverage) {
  return html`${v.sessions === 'left_out' ? html`<p>Agent sessions are not in these figures. Choose a shorter period.</p>` : nothing}
  ${v.backfilling || v.counted_since ? html`<p>Older runs are still being counted. ${v.counted_since ? 'Figures before ' + new Date(v.counted_since).toLocaleDateString() + ' may be low.' : ''}</p>` : nothing}
  ${v.covered?.requests ? html`<p>Covered by subscription: ${v.covered.requests} requests${v.covered.api_equivalent != null ? ', about ' + usd(v.covered.api_equivalent) + ' at API prices' : ''}. Not in the figure.</p>` : nothing}`;
}
export function spendLink(key?: string) {
  return consoleHref(
    '/console/spend?group=pull_request' +
      (key ? '&pr=' + encodeURIComponent(key) : '')
  );
}
export const readSummary = (params: URLSearchParams, signal: AbortSignal) =>
  read<CostSummary>('/cost/pull-requests/summary', params, signal);
export const readPull = (params: URLSearchParams, signal: AbortSignal) =>
  read<PullDetail>('/cost/pull-request', params, signal);
export function caseLines(d: PullDetail) {
  const { review, runs, sessions } = d.parts;
  return html`${d.is_review ? html`<div>Review of ${d.repository} #${d.number}: <b>${partCost(review)}</b> over ${review.count} ${review.count === 1 ? 'attempt' : 'attempts'}.</div>` : nothing}
    <div>
      All work on #${d.number}: ${d.status === 'Partial' ? 'at least ' : ''}<b
        >${estimatedStop(d.amount)}</b
      >
      ${d.unpriced_requests ? d.unpriced_requests + (d.unpriced_requests === 1 ? ' request' : ' requests') + ' had no price. ' : ''}
      <span class="meta"
        >Review ${usd(review.amount)} · Other runs ${usd(runs.amount)} ·
        ${d.sessions === 'left_out' ? 'Sessions not counted.' : 'Sessions ' + usd(sessions.amount)}
        ${d.older_sessions ? 'Sessions from the last 90 days.' : ''}</span
      >
      · <a href=${spendLink(d.key)}>Open in Spend</a>
    </div>
    ${caveats({ ...d, sessions: undefined })}`;
}
