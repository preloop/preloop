/**
 * Bulk decisions and the new-since-last-visit dot of the console Inbox.
 *
 * Every row this person may dismiss is selectable. Only rows a person can
 * decide from the row itself can also be decided together: a plain approval
 * (no required reason, no answer form, not a question, not their own request,
 * not corrected by an approver)
 * and an extension with one exact version that can be read here. Anything that
 * needs a reason, an answer or a version choice is decided one at a time.
 */
import { visibleLine } from './utils/visible-text';
import { visibleApprovalArguments } from './utils/approval-identity';
import { mustReview, type ApprovalEvidence } from './components/inbox-decision';
import { isHeld } from './approval-hold';
import { decideApprovalsBatch } from './api';
import { hasDecisionFacts, type InboxRow } from './console-inbox-item';
import { opensFirst } from './utils/extension-risk';
import { mayDecideExtensions, nameOf, stepOf } from './utils/extension-step';

export type BulkChoice = 'approve' | 'deny' | 'dismiss';

interface ApprovalLike {
  request_id?: string;
  arguments_version?: number;
  argument_changes?: readonly unknown[] | null;
  own?: boolean;
  can_approve?: boolean;
  require_reason?: boolean;
  has_answer_form?: boolean;
  item_kind?: string | null;
  question?: string | null;
  tool?: string;
}

/** Whether a row can be selected: to decide it, or to dismiss it. */
export function selectable(row: InboxRow): boolean {
  return (
    row.state === 'waiting' &&
    !isHeld(row.id) &&
    (!!row.can_dismiss || bulkKind(row) !== null)
  );
}

/**
 * Whether Select all takes a row. An approval whose own row offers Review, not
 * Approve, has to be read first, so only its own checkbox selects it. So does
 * an extension with a risk or an unfinished check. That is also true when the
 * selection can only be dismissed.
 */
export function selectedByAll(row: InboxRow): boolean {
  return (
    selectable(row) &&
    !opensFirst(row) &&
    !(
      row.kind === 'approvals' &&
      mustReview(row.evidence as unknown as ApprovalEvidence)
    )
  );
}

export interface BulkGroup {
  rows: InboxRow[];
  /** The arguments every call of the group has in common. */
  same: Record<string, unknown>;
  /** The names of the arguments that differ, all of them identifiers. */
  differ: string[];
  /** The row of each call offers Review, not Approve. */
  review: boolean;
}

/**
 * Calls that ask for the same, together. What stands out comes first: calls
 * to read before approving, then the smallest groups with the largest numbers.
 *
 * Two calls are alike when they use the same tool on the same server for the
 * same agent and their arguments match. A text that is different in every one
 * of them, like a customer, names the call and does not set it apart. A
 * different number always does.
 */
export function bulkGroups(rows: readonly InboxRow[]): BulkGroup[] {
  const facts = rows.map((row) => {
    const evidence = row.evidence as unknown as ApprovalEvidence;
    const args = visibleApprovalArguments(evidence.arguments ?? {});
    const kind = JSON.stringify([
      evidence.agent,
      evidence.server,
      evidence.tool,
      Object.keys(args).sort(),
    ]);
    return { row, args, kind, review: mustReview(evidence) };
  });
  const kinds = new Map<string, typeof facts>();
  for (const fact of facts)
    kinds.set(fact.kind, [...(kinds.get(fact.kind) ?? []), fact]);
  const groups: BulkGroup[] = [];
  for (const alike of kinds.values()) {
    const names = Object.keys(alike[0].args).filter(
      (key) =>
        alike.length > 1 &&
        alike.every(({ args }) => typeof args[key] === 'string') &&
        new Set(alike.map(({ args }) => args[key])).size === alike.length
    );
    const bySame = new Map<string, BulkGroup>();
    for (const { row, args, review } of alike) {
      const same = Object.fromEntries(
        Object.entries(args)
          .filter(([key]) => !names.includes(key))
          .sort(([a], [b]) => a.localeCompare(b))
      );
      const key = JSON.stringify([review, same]);
      const group = bySame.get(key);
      if (group) group.rows.push(row);
      else bySame.set(key, { rows: [row], same, differ: names, review });
    }
    groups.push(...bySame.values());
  }
  const largest = ({ same }: BulkGroup): number =>
    Math.max(
      0,
      ...Object.values(same)
        .map((value) => Math.abs(Number(value)))
        .filter(Number.isFinite)
    );
  return groups.sort(
    (a, b) =>
      Number(b.review) - Number(a.review) ||
      a.rows.length - b.rows.length ||
      largest(b) - largest(a)
  );
}

/** Whether a row can join a bulk decision at all. */
export function bulkKind(row: InboxRow): 'approval' | 'extension' | null {
  if (row.state !== 'waiting' || !row.eligible) return null;
  if (row.kind === 'approvals') {
    const e = row.evidence as ApprovalLike;
    if (!hasDecisionFacts(row) || e.own || e.can_approve !== true) return null;
    if (e.require_reason || e.has_answer_form) return null;
    // What an approver changed is read on its own before anybody approves it.
    if (e.argument_changes?.length) return null;
    if (e.question || (e.item_kind && e.item_kind !== 'approval')) return null;
    return 'approval';
  }
  // What cannot be read here is decided alone, after its own question.
  if (row.kind === 'discoveries')
    return stepOf(row) === 'decide' && mayDecideExtensions()
      ? 'extension'
      : null;
  return null;
}

/** The actions all of these rows share. */
export function bulkChoices(rows: readonly InboxRow[]): BulkChoice[] {
  const dismiss: BulkChoice[] =
    rows.length && rows.every((row) => row.can_dismiss) ? ['dismiss'] : [];
  return rows.length && rows.every((row) => bulkKind(row) !== null)
    ? [...dismiss, 'deny', 'approve']
    : dismiss;
}

/** A readable name for a confirm dialog or a failure line. */
export function bulkName(row: InboxRow): string {
  if (row.kind === 'discoveries') return nameOf(row);
  return visibleLine((row.evidence as ApprovalLike).tool || row.title);
}

export interface BulkOutcome {
  done: InboxRow[];
  failed: Array<{ row: InboxRow; message: string }>;
  /** Decided by somebody else, or by the clock, before this decision. */
  lost: Array<{ row: InboxRow; status?: string }>;
}

/** The batch writer only handles approval requests. */
export async function runBulk(
  rows: readonly InboxRow[],
  choice: Exclude<BulkChoice, 'dismiss'>
): Promise<BulkOutcome> {
  const outcome: BulkOutcome = { done: [], failed: [], lost: [] };
  const approvals = rows.filter((row) => bulkKind(row) === 'approval');
  if (approvals.length !== rows.length)
    throw new Error('Only approval requests are decided here.');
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
        choice === 'approve',
        undefined,
        Object.fromEntries(
          [...byRequest].map(([id, row]) => [
            id,
            (row.evidence as ApprovalLike).arguments_version,
          ])
        )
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
        else if (result?.status && result.status !== 'pending')
          outcome.lost.push({ row, status: result.status });
        else if (result?.error === 'Approval request not found')
          outcome.lost.push({ row });
        else
          outcome.failed.push({
            row,
            message: result?.error || 'no result returned',
          });
      }
    } catch (error) {
      const message =
        error instanceof Error ? error.message : 'the decisions were not saved';
      for (const row of approvals) outcome.failed.push({ row, message });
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

const KEYS_STORAGE_KEY = 'preloop.inbox.letterKeys';

/** Whether J, K and X act in the Inbox. On until turned off here. */
export function letterKeysOn(): boolean {
  try {
    return window.localStorage.getItem(KEYS_STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

/** Remember the choice in this browser. Without storage it lasts for the page. */
export function saveLetterKeys(on: boolean): void {
  try {
    window.localStorage.setItem(KEYS_STORAGE_KEY, on ? 'on' : 'off');
  } catch {
    // The page keeps the choice until it closes.
  }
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
