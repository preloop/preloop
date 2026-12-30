import { expect } from '@open-wc/testing';

import {
  APPROVAL_REQUESTS_PAGE_LIMIT,
  approvalDecisionCause,
  approvalOutcomeLabel,
  approvalStatusLabel,
  approvalStatusVariant,
  decisionOutcome,
  formatNextWaitingLabel,
  isExpiringSoon,
  isUnexpiredPendingRequest,
  millisUntilExpiry,
  normalizeApprovalRequest,
  heldCallNews,
  isAbandoned,
  liveRuleContext,
  partitionApprovalRequests,
  historyDetail,
  requestsHoldingAgentUp,
  approvalOutcomeLabel,
  canOverruleDefault,
  DEFAULT_APPLIED_LABEL,
  timeoutNotice,
} from './approvals';
import type { ApprovalRequest } from '../types';

const NOW = Date.parse('2026-09-05T12:00:00Z');

function request(overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
  return {
    id: 'ar-1',
    account_id: 'acc-1',
    tool_configuration_id: 'tc-1',
    approval_workflow_id: 'aw-1',
    execution_id: null,
    tool_name: 'Bash',
    tool_args: {},
    agent_reasoning: null,
    status: 'pending',
    requested_at: '2026-09-05T11:55:00Z',
    resolved_at: null,
    expires_at: '2026-09-05T12:05:00Z',
    approver_comment: null,
    ...overrides,
  } as ApprovalRequest;
}

describe('approval normalisation', () => {
  it('treats a pending request with an expiry ahead as live', () => {
    expect(isUnexpiredPendingRequest(request(), NOW)).to.be.true;
    expect(normalizeApprovalRequest(request(), NOW).status).to.equal('pending');
  });

  it('treats a pending request past its expiry as timed out', () => {
    const stale = request({ expires_at: '2026-07-13T15:04:10Z' });
    expect(isUnexpiredPendingRequest(stale, NOW)).to.be.false;
    const normalized = normalizeApprovalRequest(stale, NOW);
    expect(normalized.status).to.equal('expired');
    expect(normalized.resolved_at).to.equal('2026-07-13T15:04:10Z');
  });

  it('waits for the server to settle an opted-in timeout', () => {
    const due = request({
      expires_at: '2026-09-05T11:59:59Z',
      timeout_decision: 'approve',
    });
    expect(isUnexpiredPendingRequest(due, NOW)).to.be.false;
    expect(normalizeApprovalRequest(due, NOW)).to.equal(due);
    const outcome = approvalDecisionCause({
      ...due,
      status: 'approved',
      auto_approved_reason: 'timeout',
    });
    expect(outcome.label).to.equal('Approved at timeout');
    expect(outcome.decider).to.equal('Preloop');
  });

  it('names an applied default and who can replace it', () => {
    const applied = request({
      status: 'approved',
      auto_approved_reason: 'question_default',
      defaulted_at: '2026-09-05T11:00:00Z',
    });
    expect(approvalOutcomeLabel(applied)).to.equal(DEFAULT_APPLIED_LABEL);
    expect(approvalDecisionCause(applied).description).to.contain(
      'No person approved it'
    );
    expect(canOverruleDefault(applied, NOW)).to.be.true;
    expect(canOverruleDefault(applied, NOW + 8 * 86_400_000)).to.be.false;
    expect(canOverruleDefault({ ...applied, auto_approved_reason: null }, NOW))
      .to.be.false;
  });

  it('shows the deadline of a default in local time', () => {
    const at = '2026-09-05T16:20:00Z';
    const local = new Date(at).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
    });
    for (const utc of ['16:20', '2026-09-05 16:20'])
      expect(
        timeoutNotice(
          `If you do not answer by ${utc} UTC, the agent goes ahead with: A, B`,
          at,
          Date.parse(at)
        )
      ).to.equal(
        `If you do not answer by ${local}, the agent goes ahead with: A, B`
      );
    expect(timeoutNotice('Something else', at)).to.equal('Something else');
    expect(timeoutNotice(null, at)).to.equal('');
  });

  it('keeps a pending request without an expiry live', () => {
    const open = request({ expires_at: null });
    expect(isUnexpiredPendingRequest(open, NOW)).to.be.true;
    expect(normalizeApprovalRequest(open, NOW).status).to.equal('pending');
  });

  it('leaves an already resolved request untouched', () => {
    const approved = request({
      status: 'approved',
      resolved_at: '2026-09-05T11:58:00Z',
    });
    expect(normalizeApprovalRequest(approved, NOW)).to.equal(approved);
    expect(isUnexpiredPendingRequest(approved, NOW)).to.be.false;
  });

  it('keeps an existing resolved_at when the expiry passed', () => {
    const stale = request({
      expires_at: '2026-07-13T15:04:10Z',
      resolved_at: '2026-07-13T15:04:11Z',
    });
    expect(normalizeApprovalRequest(stale, NOW).resolved_at).to.equal(
      '2026-07-13T15:04:11Z'
    );
  });
});

describe('approval expiry', () => {
  it('reports the time left, and nothing when there is no expiry', () => {
    expect(millisUntilExpiry(request(), NOW)).to.equal(5 * 60 * 1000);
    expect(millisUntilExpiry(request({ expires_at: null }), NOW)).to.be.null;
  });

  it('flags an expiry inside five minutes and not one beyond it', () => {
    expect(isExpiringSoon(request({ expires_at: '2026-09-05T12:04:00Z' }), NOW))
      .to.be.true;
    expect(isExpiringSoon(request({ expires_at: '2026-09-05T12:41:00Z' }), NOW))
      .to.be.false;
    expect(isExpiringSoon(request({ expires_at: '2026-09-05T11:59:00Z' }), NOW))
      .to.be.false;
  });
});

describe('isAbandoned', () => {
  const rule_context = { caller_stopped_at: '2026-01-01T00:00:00Z' } as never;

  it('is an undecided call whose agent has gone', () => {
    expect(isAbandoned(request({ rule_context }))).to.be.true;
    expect(isAbandoned(request())).to.be.false;
    expect(isAbandoned(request({ rule_context, status: 'approved' }))).to.be
      .false;
  });

  it('is never a question whose answer is still collected', () => {
    expect(isAbandoned({ rule_context, item_kind: 'decide' })).to.be.false;
  });
});

describe('a live message without the call details', () => {
  const stopped = '2026-01-01T00:00:00Z';
  const slim = (caller_state: object, over: object = {}) => ({
    type: 'approval_updated',
    approval_request_id: 'large-1',
    tool_name: 'large_tool',
    status: 'pending',
    details_omitted: true,
    caller_state,
    ...over,
  });

  it('still says that the agent stopped waiting', () => {
    const state = { caller_left_at: null, caller_stopped_at: stopped };
    expect(heldCallNews(slim(state))!.evidence).to.deep.include({
      caller_stopped: true,
      did_not_run: false,
    });
    expect(
      heldCallNews(slim(state, { status: 'approved' }))!.evidence.did_not_run
    ).to.be.true;
  });

  it('still says that the agent left and may ask again', () => {
    const state = { caller_left_at: stopped, caller_stopped_at: null };
    expect(
      heldCallNews(slim(state, { awaiting_poll: true }))!.evidence
    ).to.deep.include({ caller_left: true, caller_stopped: false });
  });

  it('renews the caller state and keeps the rest of the context', () => {
    const known = { source: 'rule', caller_left_at: stopped } as never;
    expect(
      liveRuleContext(
        slim({ caller_left_at: null, caller_stopped_at: stopped }),
        known
      )
    ).to.deep.equal({
      source: 'rule',
      caller_left_at: null,
      caller_stopped_at: stopped,
    });
  });
});

describe('requestsHoldingAgentUp', () => {
  it('leaves out a call whose agent has gone, and keeps the rest', () => {
    const rule_context = { caller_stopped_at: '2026-01-01T00:00:00Z' };
    const rows = requestsHoldingAgentUp([
      { id: 'live', status: 'pending', requested_at: '2026-01-01T00:00:00Z' },
      { id: 'gone', status: 'pending', rule_context },
      { id: 'question', status: 'pending', rule_context, item_kind: 'decide' },
    ]);
    expect(rows.map((row) => row.id)).to.deep.equal(['live', 'question']);
    expect(rows[0].requested_at).to.equal('2026-01-01T00:00:00Z');
  });
});

describe('partitionApprovalRequests', () => {
  it('lists a request whose agent has gone after the live ones', () => {
    const gone = request({
      id: 'gone',
      rule_context: { caller_stopped_at: '2026-01-01T00:00:00Z' } as never,
    });
    const live = request({ id: 'live' });
    const { waiting } = partitionApprovalRequests([gone, live], NOW);
    expect(waiting.map((row) => row.id)).to.deep.equal(['live', 'gone']);
  });

  it('splits waiting from history and sorts waiting by expiry', () => {
    const later = request({ id: 'later', expires_at: '2026-09-05T12:40:00Z' });
    const soonest = request({
      id: 'soonest',
      expires_at: '2026-09-05T12:02:00Z',
    });
    const noExpiry = request({ id: 'no-expiry', expires_at: null });
    const stale = request({ id: 'stale', expires_at: '2026-07-13T15:04:10Z' });
    const approved = request({ id: 'approved', status: 'approved' });

    const { waiting, history } = partitionApprovalRequests(
      [later, approved, soonest, stale, noExpiry],
      NOW
    );

    expect(waiting.map((r) => r.id)).to.deep.equal([
      'soonest',
      'later',
      'no-expiry',
    ]);
    expect(history.map((r) => r.id)).to.deep.equal(['approved', 'stale']);
  });

  it('keeps a pending request this user already voted on out of waiting', () => {
    const voted = request({ id: 'voted', my_decision: 'declined' });
    const open = request({ id: 'open' });

    const { waiting, history } = partitionApprovalRequests([voted, open], NOW);

    expect(waiting.map((r) => r.id)).to.deep.equal(['open']);
    expect(history.map((r) => r.id)).to.deep.equal(['voted']);
  });
});

describe('decisionOutcome', () => {
  it('preserves the recorded decision cause from the response', () => {
    const cause = {
      human_decision_recorded: true,
      auto_approved_reason: null,
      decided_by_ai: false,
    };
    expect(decisionOutcome('approved', cause)).to.include(cause);
  });
  it('follows the server when a vote leaves the request pending', () => {
    expect(
      decisionOutcome('approved', {
        status: 'pending',
        resolved_at: null,
        my_decision: 'approved',
      })
    ).to.deep.equal({
      status: 'pending',
      resolved_at: null,
      my_decision: 'approved',
    });
  });

  it('assumes the decision when the server sends no body', () => {
    expect(decisionOutcome('declined', null)).to.deep.equal({
      status: 'declined',
      resolved_at: null,
      my_decision: 'declined',
    });
  });
});

describe('approvalStatusLabel', () => {
  it('reads declined as denied and expired as not answered, in sentence case', () => {
    expect(approvalStatusLabel('pending')).to.equal('Pending');
    expect(approvalStatusLabel('approved')).to.equal('Approved');
    expect(approvalStatusLabel('declined')).to.equal('Denied');
    expect(approvalStatusLabel('expired')).to.equal('Not answered');
    expect(approvalStatusLabel('cancelled')).to.equal('Cancelled');
  });
});

describe('approvalDecisionCause', () => {
  it("names the setting that answers Claude Code's own prompts", () => {
    const cause = approvalDecisionCause({
      status: 'approved',
      auto_approved_reason: 'claude_code_prompts_auto',
    } as never);
    expect(cause.label).to.equal('Approved automatically');
    expect(cause.description).to.equal(
      "Auto-approved by the setting for Claude Code's own prompts. No person reviewed this call."
    );
  });
});

describe('approvalOutcomeLabel', () => {
  const run = { at: '2026-01-01T00:00:00Z', status: 'executed' as const };
  it('claims no timeout where Claude Code also asked in its terminal', () => {
    const asked = { asked_locally_on_expiry: true };
    for (const [status, rule_context, label] of [
      ['expired', asked, 'Not answered in Preloop'],
      ['expired', { ...asked, local_run: run }, 'Allowed in the terminal'],
      ['expired', null, 'Not answered'],
      ['expired', {}, 'Not answered'],
      ['approved', asked, 'Approved'],
      ['declined', asked, 'Denied'],
    ] as const)
      expect(approvalOutcomeLabel({ status, rule_context })).to.equal(label);
  });
});

describe('approvalStatusVariant', () => {
  it('colours a denied request red and a waiting one neutral', () => {
    // DESIGN.md: pending is a state, not a problem, so it is neutral.
    expect(approvalStatusVariant('pending')).to.equal('neutral');
    expect(approvalStatusVariant('approved')).to.equal('success');
    expect(approvalStatusVariant('declined')).to.equal('danger');
    expect(approvalStatusVariant('expired')).to.equal('neutral');
    expect(approvalStatusVariant('cancelled')).to.equal('neutral');
  });
});

describe('formatNextWaitingLabel', () => {
  it('states the filtered count when the pending page is not full', () => {
    expect(formatNextWaitingLabel(7, 8)).to.equal('Next waiting (7)');
  });

  it('says 100+ when the pending page is full, not a count that looks total', () => {
    expect(formatNextWaitingLabel(99, APPROVAL_REQUESTS_PAGE_LIMIT)).to.equal(
      'Next waiting (100+)'
    );
    expect(formatNextWaitingLabel(100, APPROVAL_REQUESTS_PAGE_LIMIT)).to.equal(
      'Next waiting (100+)'
    );
  });
});

describe('historyDetail', () => {
  it('says a stored denial and expiry in the words of the page', () => {
    for (const [stored, shown] of [
      [
        'Declined by sam@example.com (1 decline(s)) via console',
        'Denied by sam@example.com via console',
      ],
      ['One decline closes this request', 'One denial closes the request'],
      [
        'Approval request declined (quorum cannot be reached: 2 decline(s))',
        'Denied: too few approvals were still possible',
      ],
      [
        'Expired: no response within the approval window',
        'Not answered: no response within the approval window',
      ],
      // Everything else stays as it was recorded.
      ['Approved by sam@example.com', 'Approved by sam@example.com'],
    ])
      expect(historyDetail(stored)).to.equal(shown);
    expect(historyDetail(null)).to.equal(undefined);
  });
});
