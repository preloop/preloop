/**
 * Decide extensions from the Inbox: exactly the versions on screen.
 *
 * The console reads each item again right before it saves. An item is saved
 * only when the version the row showed is still the one that waits, and the
 * server compares the same evidence once more in the same transaction.
 */
import { holdApproval } from './approval-hold';
import type { InboxRow } from './console-inbox-item';
import { currentConsoleSession } from './console-session';
import { DirectoryError, request } from './components/tool-directory';
import {
  invalidate,
  keyOf,
  pins,
  preflight,
  route,
  sameIdentity,
  type Approval,
  type Key,
  type Review,
  type Selection,
} from './components/extension-evidence';
import { invalidateVersionConstraints } from './extension-inventory-api';
import { extensionSelection } from './utils/extension-step';

export interface StepResult {
  row: InboxRow;
  status: 'saved' | 'changed' | 'failed';
  message?: string;
}

const approvals = '/agents/extension-approvals';
/** Decisions one request takes. */
const LIMIT = 500;
/** Reads at a time, as the review dialog does. */
const PARALLEL = 6;
export const CHANGED = 'it changed since this list was read';

const held = new Map<string, boolean>();

/** What a decision that can still be undone will do. */
export const heldChoice = (id: string): boolean | undefined => held.get(id);

/** Hold a decision for the time Undo is offered, then return what is left. */
export async function holdExtensions(
  rows: readonly InboxRow[],
  approve: boolean
): Promise<InboxRow[]> {
  for (const { id } of rows) held.set(id, approve);
  try {
    const going = await holdApproval(rows.map(({ id }) => id));
    return rows.filter(({ id }) => going.has(id));
  } finally {
    for (const { id } of rows) held.delete(id);
  }
}

interface Draft {
  row: InboxRow;
  key: Selection;
  review: Review;
  body: Record<string, unknown>;
}

/** Whether the version the row showed is still the only one that waits. */
function stillShown(key: Selection, review: Review): boolean {
  const open = review.hashes.filter((hash) => !accepted(review).includes(hash));
  return (
    review.decidable &&
    review.revision === (key.revision ?? 0) &&
    !!key.content_hash &&
    open.includes(key.content_hash) &&
    // A routed review is about its own version. Without one, a second new
    // version is something the person has not seen.
    (!!key.review_id || open.length === 1)
  );
}

function accepted(review: Review): string[] {
  return review.approval?.approval_state === 'approved' ? pins(review) : [];
}

function draft(
  row: InboxRow,
  key: Selection,
  review: Review,
  approve: boolean
): Draft {
  return {
    row,
    key,
    review,
    body: {
      ...(key.review_id ? { review_id: key.review_id } : {}),
      approval_state: approve ? 'approved' : 'unapproved',
      expected_revision: review.revision,
      evidence_revision: review.evidence_revision,
      idempotency_key: crypto.randomUUID(),
      hashes: approve ? [key.content_hash] : [],
      // A device that still runs the approved version keeps its approval.
      keep_existing_pins:
        approve && review.hashes.some((h) => accepted(review).includes(h)),
      ...(approve ? { content_scope: 'exact' } : {}),
      note: null,
      version_constraint: approve
        ? (review.approval?.version_constraint ?? null)
        : null,
    },
  };
}

function confirmed(item: Draft, approve: boolean, saved?: Approval): boolean {
  return (
    !!saved &&
    sameIdentity(item.key, saved) &&
    saved.revision === item.review.revision + 1 &&
    saved.approval_state === (approve ? 'approved' : 'unapproved') &&
    (!approve ||
      !!saved.pins?.some((pin) => pin.content_hash === item.key.content_hash))
  );
}

async function send(items: Draft[], approve: boolean): Promise<StepResult[]> {
  const decision = (item: Draft) => ({
    ...keyOf(item.key),
    decision: item.body,
  });
  if (items.length === 1) {
    const [item] = items;
    const saved = await request<Approval>(approvals + route(item.key), {
      method: 'PUT',
      body: JSON.stringify(item.body),
    });
    return [
      confirmed(item, approve, saved)
        ? { row: item.row, status: 'saved' }
        : { row: item.row, status: 'failed', message: UNCONFIRMED },
    ];
  }
  const { items: answers } = await request<{
    items: Array<Key & { status: string; result?: Approval; reason?: string }>;
  }>(approvals + '/bulk', {
    method: 'POST',
    body: JSON.stringify({ decisions: items.map(decision) }),
  });
  return items.map((item) => {
    const answer = answers.find((one) => sameIdentity(one, item.key));
    if (answer?.status === 'saved' && confirmed(item, approve, answer.result))
      return { row: item.row, status: 'saved' };
    if (answer?.status === 'conflicted')
      return { row: item.row, status: 'changed', message: CHANGED };
    return {
      row: item.row,
      status: 'failed',
      message: answer?.reason ? 'it needs its own review' : UNCONFIRMED,
    };
  });
}

const UNCONFIRMED = 'the answer could not be confirmed';

/** Why a request failed, in words that end a "Could not ..." sentence. */
function reasonOf(error: unknown): Pick<StepResult, 'status' | 'message'> {
  if (error instanceof DirectoryError) {
    if (error.status === 409) return { status: 'changed', message: CHANGED };
    if (error.status === 401 || error.status === 403)
      return { status: 'failed', message: 'you may not decide it' };
    if (error.status === 422)
      return { status: 'failed', message: 'it needs its own review' };
  }
  return { status: 'failed', message: UNCONFIRMED };
}

/**
 * Approve or deny the exact versions these rows show.
 *
 * @param rows Waiting extension rows with one version each.
 * @param approve Whether to approve. Otherwise they are denied.
 * @returns One result per row, in the order given.
 */
export async function decideExtensions(
  rows: readonly InboxRow[],
  approve: boolean
): Promise<StepResult[]> {
  if (rows.length > LIMIT)
    return [
      ...(await decideExtensions(rows.slice(0, LIMIT), approve)),
      ...(await decideExtensions(rows.slice(LIMIT), approve)),
    ];
  const results = new Map<string, StepResult>();
  const put = (result: StepResult): void =>
    void results.set(result.row.id, result);
  const session = currentConsoleSession();
  let todo = [...rows];
  // A device that reports in between changes the evidence, not the version.
  // One more read settles that. A second change is left to the person.
  for (let attempt = 0; todo.length && attempt < 2; attempt++) {
    const drafts: Draft[] = [];
    for (let i = 0; i < todo.length; i += PARALLEL)
      await Promise.all(
        todo.slice(i, i + PARALLEL).map(async (row) => {
          const key = extensionSelection(row);
          if (!key?.content_hash)
            return put({
              row,
              status: 'failed',
              message: 'it needs its own review',
            });
          try {
            const review = await preflight(key);
            if (stillShown(key, review))
              drafts.push(draft(row, key, review, approve));
            else put({ row, status: 'changed', message: CHANGED });
          } catch (error) {
            put({ row, ...reasonOf(error) });
          }
        })
      );
    if (session?.cache.disposed) break;
    if (!drafts.length) break;
    try {
      (await send(drafts, approve)).forEach(put);
    } catch (error) {
      for (const { row } of drafts) put({ row, ...reasonOf(error) });
    }
    todo = drafts
      .map(({ row }) => row)
      .filter((row) => results.get(row.id)?.status === 'changed');
  }
  if (session && !session.cache.disposed) {
    invalidate(session);
    invalidateVersionConstraints();
  }
  return rows.map(
    (row) =>
      results.get(row.id) ?? { row, status: 'failed', message: UNCONFIRMED }
  );
}
