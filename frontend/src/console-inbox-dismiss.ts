/**
 * Dismiss: close an Inbox item without deciding it.
 *
 * A dismissal never starts, resumes or prompts anything. The server says per
 * row whether this person may do it (`can_dismiss`), so an older server shows
 * no control at all.
 */
import { fetchWithAuth, restoreAttentionItem } from './api';
import {
  currentInboxCache,
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
  type InboxRow,
} from './console-inbox-item';
import { REST_API_PREFIX } from './api-path';
import { isWorkerRow } from './components/inbox-worker';

export type DismissResult =
  'dismissed' | 'already_decided' | 'changed' | 'forbidden' | 'not_found';

/** What became of one row. */
export interface Dismissal {
  id: string;
  result: DismissResult;
  /** Who closed it first, when this person may know. */
  by: string | null;
  can_restore: boolean;
}

/** The most items one request takes. */
export const DISMISS_LIMIT = 200;

/** Ask the server to close these rows, as they were shown. */
export async function dismissInboxItems(
  rows: readonly Pick<InboxRow, 'id' | 'revision'>[]
): Promise<Dismissal[]> {
  const results: Dismissal[] = [];
  for (let at = 0; at < rows.length; at += DISMISS_LIMIT) {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/console/inbox/dismiss`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          items: rows
            .slice(at, at + DISMISS_LIMIT)
            .map(({ id, revision }) => ({ id, revision })),
        }),
      }
    );
    if (!response.ok)
      throw Object.assign(new Error('Could not dismiss.'), {
        status: response.status,
        // What the earlier requests of this selection closed stays closed.
        results,
      });
    results.push(...((await response.json()).results as Dismissal[]));
  }
  return results;
}

/** Every view of the queue reads again. */
export function inboxClosed(): void {
  currentInboxCache()?.invalidate(
    'console.inbox',
    'console.inbox.count',
    'console.inbox.dismissed',
    'console.home.inbox'
  );
  window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
  void refreshInboxCount();
}

/** Undo a dismissal that can be undone: worker and advisory rows. */
export async function undoDismissal(id: string): Promise<void> {
  await restoreAttentionItem(id);
}

/** Whether the row stands for a request that closes for good. */
export function isRequestRow(row: Pick<InboxRow, 'id'>): boolean {
  return row.id.startsWith('approval:');
}

export const DISMISSED = 'Dismissed. Nothing was started.';

/** What one result means, in the place of the row or beside its button. */
export function dismissalText({ result, by }: Dismissal): string {
  switch (result) {
    case 'dismissed':
      return DISMISSED;
    case 'already_decided':
      return `Already closed${by ? ` by ${by}` : ''}. Your Dismiss changed nothing.`;
    case 'changed':
      return 'This item changed since you read it. It was not dismissed.';
    case 'forbidden':
      return 'You may not dismiss this item.';
    default:
      return 'This item is no longer here.';
  }
}

const count = (n: number, one: string, many = `${one}s`): string =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** What a bulk dismissal does, said before it runs. */
export function dismissConsequence(rows: readonly InboxRow[]): string {
  const requests = rows.filter(isRequestRow);
  const waiting = requests.filter((row) => row.asker?.state === 'waiting');
  const workers = rows.filter(isWorkerRow);
  const notices = rows.length - requests.length - workers.length;
  const parts: string[] = [];
  if (requests.length)
    parts.push(
      `${count(requests.length, 'request')} ${requests.length === 1 ? 'closes' : 'close'} without a decision.` +
        (waiting.length
          ? ` ${count(waiting.length, 'caller still waits', 'callers still wait')} and will be told not to go on. A parked flow run ends as cancelled.`
          : requests.every(({ asker }) => asker?.state === 'ended')
            ? ' No caller waits for an answer.'
            : '')
    );
  if (workers.length)
    parts.push(
      `${count(workers.length, 'worker item')} ${workers.length === 1 ? 'leaves' : 'leave'} the Inbox of everyone in this account.`
    );
  if (notices)
    parts.push(
      `${count(notices, 'notice')} ${notices === 1 ? 'is' : 'are'} hidden for everyone until ${notices === 1 ? 'it changes' : 'they change'}.`
    );
  parts.push('Nothing is started.');
  if (requests.length) parts.push('A closed request cannot be reopened.');
  return parts.join(' ');
}

/** The outcome of a bulk dismissal in one line. */
export function dismissSummary(results: readonly Dismissal[]): string {
  const of = (...kinds: DismissResult[]): number =>
    results.filter(({ result }) => kinds.includes(result)).length;
  const done = of('dismissed');
  const lost = of('already_decided', 'not_found');
  const changed = of('changed');
  const refused = of('forbidden');
  return [
    done ? `Dismissed ${done.toLocaleString()}. Nothing was started.` : '',
    lost ? `${lost.toLocaleString()} had already been closed.` : '',
    changed
      ? `${changed.toLocaleString()} changed since you read ${changed === 1 ? 'it' : 'them'} and ${changed === 1 ? 'was' : 'were'} not dismissed.`
      : '',
    refused
      ? `${refused.toLocaleString()} ${refused === 1 ? 'is' : 'are'} not yours to dismiss.`
      : '',
  ]
    .filter(Boolean)
    .join(' ');
}
