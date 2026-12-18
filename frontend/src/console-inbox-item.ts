import type { ConsoleScope } from './console-read-cache';
import { sameScope } from './console-read-cache';
import type { CursorSource } from './console-paging';

export type InboxKind =
  | 'access'
  | 'discoveries'
  | 'approvals'
  | 'failures'
  | 'limits'
  | 'questions'
  | 'assignments';

/** The server projects evidence and eligibility before paging and counting. */
export interface ConsoleInboxItem<Evidence = unknown> {
  readonly id: string;
  readonly kind: InboxKind;
  readonly scope: ConsoleScope;
  readonly eligible: boolean;
  /** Urgent first, then nearest deadline, oldest request and stable id. */
  readonly sortKey: readonly [
    priority: number,
    deadline: number | null,
    requested: number,
    id: string,
  ];
  readonly evidence: Evidence;
  readonly decisionRevision: string;
  readonly caseId?: string;
}

export type InboxSource<Evidence> = CursorSource<ConsoleInboxItem<Evidence>>;

/** Reject a misrouted item even when a source reuses ids across accounts. */
export function canDecide(
  item: ConsoleInboxItem,
  scope: ConsoleScope
): boolean {
  return (
    item.eligible === true &&
    sameScope(item.scope, scope) &&
    item.id.length > 0 &&
    item.sortKey[3] === item.id &&
    item.evidence != null &&
    item.decisionRevision.length > 0
  );
}
