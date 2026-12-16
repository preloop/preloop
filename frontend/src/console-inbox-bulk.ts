/**
 * Bulk decisions and the new-since-last-visit dot of the console Inbox.
 *
 * Only rows a person can decide from the row itself are selectable: a plain
 * approval (no required reason, no answer form, not a question, not their own
 * request) and an undecided extension. Anything that needs a reason, an
 * answer or a version choice is decided one at a time.
 */
import { decideApprovalsBatch } from './api';
import { hasDecisionFacts, type InboxRow } from './console-inbox-item';
import {
  setBulkExtensionApproval,
  type ExtensionKey,
} from './extension-inventory-api';

export type BulkChoice = 'approve' | 'deny';

interface ApprovalLike {
  request_id?: string;
  own?: boolean;
  can_approve?: boolean;
  require_reason?: boolean;
  has_answer_form?: boolean;
  item_kind?: string | null;
  question?: string | null;
  tool?: string;
}

interface DiscoveryLike {
  agent_kind?: string;
  extension_kind?: string;
  extension_id?: string;
  name?: string;
  approval_state?: string;
}

/** Whether a row can join a bulk decision at all. */
export function bulkKind(row: InboxRow): 'approval' | 'extension' | null {
  if (row.state !== 'waiting' || !row.eligible) return null;
  if (row.kind === 'approvals') {
    const e = row.evidence as ApprovalLike;
    if (!hasDecisionFacts(row) || e.own || e.can_approve !== true) return null;
    if (e.require_reason || e.has_answer_form) return null;
    if (e.question || (e.item_kind && e.item_kind !== 'approval')) return null;
    return 'approval';
  }
  if (row.kind === 'discoveries') {
    const e = row.evidence as DiscoveryLike;
    if (!e.extension_id || !e.extension_kind || e.extension_kind === 'agent')
      return null;
    if (!e.agent_kind || e.approval_state !== 'unknown') return null;
    return 'extension';
  }
  return null;
}

/** The actions every selected row offers: Deny only when all are approvals. */
export function bulkChoices(rows: readonly InboxRow[]): BulkChoice[] {
  if (!rows.length) return [];
  const kinds = new Set(rows.map(bulkKind));
  if (kinds.has(null)) return [];
  return kinds.size === 1 && kinds.has('approval')
    ? ['approve', 'deny']
    : ['approve'];
}

/** A readable name for a confirm dialog or a failure line. */
export function bulkName(row: InboxRow): string {
  if (row.kind === 'discoveries') {
    const e = row.evidence as DiscoveryLike;
    return e.name || e.extension_id || row.title;
  }
  return (row.evidence as ApprovalLike).tool || row.title;
}

export interface BulkOutcome {
  done: InboxRow[];
  failed: Array<{ row: InboxRow; message: string }>;
}

/**
 * Decide the selection. Approvals go in one batch the server answers per id,
 * so an expired or reassigned request fails alone. Extensions are saved in
 * one account-wide write that pins the content devices currently report.
 */
export async function runBulk(
  rows: readonly InboxRow[],
  choice: BulkChoice
): Promise<BulkOutcome> {
  const outcome: BulkOutcome = { done: [], failed: [] };
  const approvals = rows.filter((row) => bulkKind(row) === 'approval');
  const extensions = rows.filter((row) => bulkKind(row) === 'extension');
  if (approvals.length) {
    const byRequest = new Map(
      approvals.map((row) => [
        String((row.evidence as ApprovalLike).request_id),
        row,
      ])
    );
    try {
      const response = await decideApprovalsBatch(
        [...byRequest.keys()],
        choice === 'approve'
      );
      const results = new Map(
        (response?.results ?? []).map((result) => [String(result.id), result])
      );
      const expected = choice === 'approve' ? 'approved' : 'declined';
      for (const [id, row] of byRequest) {
        const result = results.get(id);
        if (
          result?.ok === true &&
          (result.status == null || result.status === expected)
        )
          outcome.done.push(row);
        else
          outcome.failed.push({
            row,
            message:
              result?.status === 'expired'
                ? 'expired'
                : result?.error || 'no result returned',
          });
      }
    } catch (error) {
      const message =
        error instanceof Error ? error.message : 'the decisions were not saved';
      for (const row of approvals) outcome.failed.push({ row, message });
    }
  }
  if (extensions.length && choice === 'approve') {
    const keys = extensions.map((row) => {
      const e = row.evidence as DiscoveryLike;
      return {
        agent_kind: String(e.agent_kind),
        extension_kind: e.extension_kind,
        extension_id: String(e.extension_id),
        approval_state: 'unknown',
      } as ExtensionKey;
    });
    try {
      await setBulkExtensionApproval(keys, 'approved', true);
      outcome.done.push(...extensions);
    } catch (error) {
      const message =
        error instanceof Error ? error.message : 'the decisions were not saved';
      for (const row of extensions) outcome.failed.push({ row, message });
    }
  }
  return outcome;
}

/** Shared with the classic approvals list so a visit to either clears the dot. */
export const SEEN_STORAGE_KEY = 'preloop.approvals.seen';
const SEEN_LIMIT = 500;

/** The id the dot remembers: the request id for approvals, else the row id. */
export function seenKey(row: InboxRow): string {
  const request = (row.evidence as ApprovalLike).request_id;
  return row.kind === 'approvals' || row.kind === 'questions'
    ? String(request ?? row.id)
    : row.id;
}

function readSeen(): string[] {
  try {
    const raw = window.localStorage.getItem(SEEN_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.map(String) : [];
  } catch {
    return [];
  }
}

/**
 * Return the waiting rows new since the last visit and remember them, so the
 * dot shows once. The very first visit marks nothing: everything would be new.
 */
export function markNewSinceLastVisit(rows: readonly InboxRow[]): Set<string> {
  let stored: string | null = null;
  try {
    stored = window.localStorage.getItem(SEEN_STORAGE_KEY);
  } catch {
    return new Set();
  }
  const seen = new Set(readSeen());
  const waiting = rows.filter((row) => row.state === 'waiting');
  const fresh = waiting.filter((row) => !seen.has(seenKey(row)));
  if (fresh.length) {
    try {
      window.localStorage.setItem(
        SEEN_STORAGE_KEY,
        JSON.stringify([...seen, ...fresh.map(seenKey)].slice(-SEEN_LIMIT))
      );
    } catch {
      // A blocked or full storage only costs the dot, never the list.
    }
  }
  if (stored === null) return new Set();
  return new Set(fresh.map((row) => row.id));
}
