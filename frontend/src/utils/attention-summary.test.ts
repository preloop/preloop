/**
 * The counts the header bell repeats. They have to be the strip's counts,
 * including the low-severity rule, or the bell and the strip disagree again.
 */
import { expect } from '@open-wc/testing';

import {
  deriveAttentionItems,
  type AttentionItem,
  type AttentionKind,
  type AttentionSeverity,
} from './attention';
import { invalidateApiCaches } from '../api';
import {
  ATTENTION_SUMMARY_STORAGE_KEY,
  formatAttentionSummary,
  publishAttentionSummary,
  readAttentionSummary,
  summariseAttentionItems,
  withLiveApprovalCount,
} from './attention-summary';

function item(
  kind: AttentionKind,
  severity: AttentionSeverity = 'warning'
): AttentionItem {
  return {
    id: `${kind}:${Math.random()}`,
    kind,
    severity,
    title: 'Something',
    detail: 'happened',
    href: '/console/attention',
    at: null,
    fingerprint: 'fingerprint',
    dismissable: true,
  };
}

describe('attention summary', () => {
  afterEach(() => {
    sessionStorage.removeItem(ATTENTION_SUMMARY_STORAGE_KEY);
  });

  it('counts per kind in the console order', () => {
    const summary = summariseAttentionItems([
      item('pricing'),
      item('flow'),
      item('flow'),
    ]);
    expect(summary.total).to.equal(3);
    expect(summary.counts).to.eql([
      { kind: 'flow', count: 2 },
      { kind: 'pricing', count: 1 },
    ]);
    expect(summary.lowOnly).to.equal(false);
  });

  it('drops low items while anything louder is open', () => {
    const summary = summariseAttentionItems([
      item('flow', 'critical'),
      item('model', 'low'),
    ]);
    expect(summary.total).to.equal(1);
    expect(summary.counts).to.eql([{ kind: 'flow', count: 1 }]);
  });

  it('words a list of low items as worth a look', () => {
    const summary = summariseAttentionItems([item('model', 'low')]);
    expect(summary.lowOnly).to.equal(true);
    expect(formatAttentionSummary(summary)).to.equal(
      '1 item worth a look: 1 model'
    );
  });

  it('reads back what it published, and says nothing at zero', () => {
    publishAttentionSummary([item('flow'), item('pricing')]);
    const stored = readAttentionSummary();
    expect(formatAttentionSummary(stored)).to.equal(
      '2 items need attention: 1 flow, 1 pricing question'
    );

    publishAttentionSummary([]);
    expect(formatAttentionSummary(readAttentionSummary())).to.equal('');
    expect(formatAttentionSummary(null)).to.equal('');
  });

  it('includes generic extensions and replaces their count on every refresh', () => {
    publishAttentionSummary([item('extension'), item('model', 'low')]);
    expect(formatAttentionSummary(readAttentionSummary())).to.equal(
      '1 item needs attention: 1 extension'
    );
    publishAttentionSummary([item('flow')]);
    expect(formatAttentionSummary(readAttentionSummary())).to.equal(
      '1 item needs attention: 1 flow'
    );
    publishAttentionSummary([]);
    expect(readAttentionSummary()?.total).to.equal(0);
  });

  it('is forgotten when the account changes', () => {
    publishAttentionSummary([item('flow')]);
    expect(readAttentionSummary()?.total).to.equal(1);

    // What an auth change runs. Sign-out navigates with location.href, which
    // keeps sessionStorage for the tab, so the counts have to be dropped here
    // or the next account reads the previous one's.
    invalidateApiCaches();
    expect(readAttentionSummary()).to.equal(null);
  });
});

// #2822: approvals come from the header's live list, other kinds from the
// snapshot, so the bell matches the sidebar's Approvals badge.
describe('withLiveApprovalCount', () => {
  it('keeps policy reviews when live tool approvals arrive and clear', () => {
    const { items } = deriveAttentionItems({
      policyProposals: [
        {
          id: 'change',
          kind: 'policy_change',
          status: 'pending',
          summary: { added: 1, changed: 0, removed: 0, loosens: false },
          proposer: { user_id: 'member' },
          expires_at: new Date(Date.now() + 3600000).toISOString(),
          checks: { schema: 'passed', examples: [], warnings: [] },
          simulation: { days: 7, compared: 1, changed: 1, sampled: 1 },
          diff: { changes: [] },
        },
      ],
    });
    publishAttentionSummary(items);
    const policyOnly = withLiveApprovalCount(readAttentionSummary(), 0);
    expect(formatAttentionSummary(policyOnly)).to.equal(
      '1 item needs attention: 1 approval'
    );
    const mixed = withLiveApprovalCount(policyOnly, 2);
    expect(mixed?.total).to.equal(3);
    expect(withLiveApprovalCount(mixed, 0)).to.deep.equal(policyOnly);
  });

  it('keeps no summary as none', () => {
    expect(withLiveApprovalCount(null, 1)).to.equal(null);
  });

  it('replaces a stale approval count and keeps the other kinds', () => {
    const result = withLiveApprovalCount(
      {
        total: 3,
        counts: [
          { kind: 'approval', count: 2 },
          { kind: 'flow', count: 1 },
        ],
        lowOnly: false,
      },
      1
    );
    expect(result).to.deep.equal({
      total: 2,
      counts: [
        { kind: 'approval', count: 1 },
        { kind: 'flow', count: 1 },
      ],
      lowOnly: false,
    });
  });

  it('drops the approval kind when none is pending any more', () => {
    const result = withLiveApprovalCount(
      { total: 1, counts: [{ kind: 'approval', count: 1 }], lowOnly: false },
      0
    );
    expect(result?.total).to.equal(0);
    expect(result?.counts).to.deep.equal([]);
  });

  it('lets a live approval replace a low-only slice', () => {
    const result = withLiveApprovalCount(
      { total: 2, counts: [{ kind: 'model', count: 2 }], lowOnly: true },
      1
    );
    expect(result).to.deep.equal({
      total: 1,
      counts: [{ kind: 'approval', count: 1 }],
      lowOnly: false,
    });
  });
});
