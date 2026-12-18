/**
 * What the console header knows about the attention items, without asking.
 *
 * The bell used to say "No notifications" while the amber strip one line
 * below it said "2 need attention", which reads as a contradiction even
 * though both are true (there are no notification rows, and there are two
 * attention items). The header cannot afford the nine requests the attention
 * rules need on every page, so whoever already derived the items publishes
 * the counts here: the Overview strip and the Attention page. The header
 * reads the last published summary and states it in the empty state.
 *
 * The summary lives in sessionStorage so it survives a route change inside
 * the tab, and an event carries it to any header already on screen.
 */
import {
  ATTENTION_KIND_ORDER,
  attentionKindChipLabel,
  type AttentionItem,
  type AttentionKind,
} from './attention';

export interface AttentionSummary {
  /** How many items the strip would show. */
  total: number;
  /** Subset of approvals that the live tool-call feed cannot replace. */
  policyReviews?: number;
  /** Per kind, in the console's kind order; kinds with no item are absent. */
  counts: Array<{ kind: AttentionKind; count: number }>;
  /**
   * True when every item is low severity (a model priced at $0): those are a
   * question, not a problem, and the strip words them "worth a look".
   */
  lowOnly: boolean;
}

export const ATTENTION_SUMMARY_EVENT = 'preloop-attention-summary';
/**
 * Exported so `invalidateApiCaches` can drop it on an auth change: the counts
 * are account-scoped, and signing out keeps sessionStorage for the tab.
 */
export const ATTENTION_SUMMARY_STORAGE_KEY = 'preloop:attention-summary';
const STORAGE_KEY = ATTENTION_SUMMARY_STORAGE_KEY;

/** The same slice the Overview strip shows: loud items, or the low ones alone. */
export function summariseAttentionItems(
  items: AttentionItem[]
): AttentionSummary {
  const loud = items.filter((item) => item.severity !== 'low');
  const lowOnly = loud.length === 0;
  const shown = lowOnly ? items : loud;
  const counts: AttentionSummary['counts'] = ATTENTION_KIND_ORDER.map(
    (kind) => ({
      kind,
      count: shown.filter((item) => item.kind === kind).length,
    })
  ).filter((entry) => entry.count > 0);
  const policyReviews = shown.filter((item) => item.policyProposal).length;
  return {
    total: shown.length,
    counts,
    lowOnly,
    ...(policyReviews && { policyReviews }),
  };
}

/** A revoked scope has no summary. An answered empty list has a count of zero. */
export function publishAttentionSummary(items: AttentionItem[] | null): void {
  publishSummary(items === null ? null : summariseAttentionItems(items));
}

function publishSummary(summary: AttentionSummary | null): void {
  try {
    if (summary === null) sessionStorage.removeItem(STORAGE_KEY);
    else sessionStorage.setItem(STORAGE_KEY, JSON.stringify(summary));
  } catch {
    // A full or blocked sessionStorage costs the header its memory across
    // route changes, nothing else.
  }
  window.dispatchEvent(
    new CustomEvent<AttentionSummary | null>(ATTENTION_SUMMARY_EVENT, {
      detail: summary,
    })
  );
}

/** A standalone review can finish after the Classic strip has unmounted. */
export function updatePolicyReviewCount(count: number): void {
  const summary = readAttentionSummary();
  if (!summary) return;
  const approvals = summary.counts.find((entry) => entry.kind === 'approval');
  const tools = Math.max(
    0,
    (approvals?.count ?? 0) - (summary.policyReviews ?? 0)
  );
  publishSummary(
    withLiveApprovalCount({ ...summary, policyReviews: count }, tools)
  );
}

export function readAttentionSummary(): AttentionSummary | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AttentionSummary;
    if (typeof parsed?.total !== 'number' || !Array.isArray(parsed.counts)) {
      return null;
    }
    const counts = parsed.counts.filter((entry) =>
      ATTENTION_KIND_ORDER.includes(entry.kind)
    );
    return {
      ...parsed,
      counts,
      total: counts.reduce((sum, entry) => sum + entry.count, 0),
    };
  } catch {
    return null;
  }
}

/**
 * "2 items need attention: 1 flow, 1 pricing", in the strip's own words.
 * Empty when there is nothing to say, so the caller can render nothing.
 */
export function formatAttentionSummary(
  summary: AttentionSummary | null
): string {
  if (!summary || summary.total < 1) return '';
  const noun = summary.total === 1 ? 'item' : 'items';
  const verb = summary.lowOnly
    ? 'worth a look'
    : summary.total === 1
      ? 'needs attention'
      : 'need attention';
  const parts = summary.counts.map((entry) =>
    attentionKindChipLabel(entry.kind, entry.count)
  );
  const detail = parts.length ? `: ${parts.join(', ')}` : '';
  return `${summary.total} ${noun} ${verb}${detail}`;
}

/**
 * Replace the tool-call portion of the approval count with the live one.
 *
 * The summary is a snapshot taken when the Overview or the Attention page
 * last derived the items; approvals arrive and resolve between snapshots.
 * The header keeps the live list of approvals awaiting the caller (the same
 * list behind the sidebar's Approvals badge), so the bell counts approvals
 * from that list and keeps policy reviews from the snapshot. Otherwise the
 * bell and the badge disagree about the same approval (#2822).
 *
 * @param summary The last published summary, or null when none was.
 * @param liveApprovals Unexpired pending approvals awaiting the caller.
 * @returns The adjusted summary, or null when there was none to adjust.
 */
export function withLiveApprovalCount(
  summary: AttentionSummary | null,
  liveApprovals: number
): AttentionSummary | null {
  if (!summary) return null;
  const others = summary.counts.filter((entry) => entry.kind !== 'approval');
  const count = liveApprovals + (summary.policyReviews ?? 0);
  const approvals: AttentionSummary['counts'] =
    count > 0 ? [{ kind: 'approval', count }] : [];
  // Approvals are never low severity: one waiting approval makes the slice
  // the loud items, so low-only counts drop out of it.
  if (summary.lowOnly) {
    if (count === 0) return summary;
    return { ...summary, total: count, counts: approvals, lowOnly: false };
  }
  const counts = ATTENTION_KIND_ORDER.flatMap((kind) =>
    kind === 'approval'
      ? approvals
      : others.filter((entry) => entry.kind === kind)
  );
  const total = counts.reduce((sum, entry) => sum + entry.count, 0);
  return { ...summary, total, counts, lowOnly: false };
}
