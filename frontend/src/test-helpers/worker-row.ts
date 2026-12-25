import type { InboxRow } from '../console-inbox-item';

/** A worker question as the Inbox projects it. */
export function workerRow(
  evidence: Record<string, unknown> = {},
  extra: Partial<InboxRow> = {}
): InboxRow {
  return {
    id: 'worker:spawn-1',
    kind: 'questions',
    priority: 1,
    deadline: null,
    requested_at: new Date().toISOString(),
    decided_at: null,
    revision: 'needs_owner:outcome-1',
    eligible: true,
    title: 'Worker docs-1 has a question',
    detail: 'Which branch? · Refresh docs · under Release conductor',
    evidence: {
      source: 'worker',
      worker_state: 'needs_owner',
      spawn_id: 'spawn-1',
      worker: 'docs-1',
      task: 'Refresh docs',
      session_id: 'worker-session',
      parent_session_id: 'parent-session',
      parent: 'Release conductor',
      running: false,
      outcome_id: 'outcome-1',
      question: 'Which branch?\nmain or release?',
      summary: 'Two branches carry the page.',
      links: [
        'javascript:alert(1)',
        'https://user:pw@example.com/pull/1',
        'https://example.com/pull/42',
      ],
      answer_to: {
        kind: 'parent',
        session_id: 'parent-session',
        name: 'Release conductor',
        agent: 'Example agent',
      },
      can_answer: true,
      ...evidence,
    },
    case_id: null,
    fingerprint: 'needs_owner:outcome-1',
    state: 'waiting',
    ...extra,
  };
}
