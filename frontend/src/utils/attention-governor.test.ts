import { expect } from '@open-wc/testing';

import { deriveAttentionItems, type AttentionInputs } from './attention';

const NOW = new Date('2026-09-02T12:00:00Z');

function hoursAgo(hours: number): string {
  return new Date(NOW.getTime() - hours * 3600_000).toISOString();
}

const hold = (heldSince: string) => ({
  flow_id: 'flow-1',
  flow_name: 'Nightly triage',
  held_by: 'bot_pr_cap',
  held_since: heldSince,
  governor: {
    held_by: 'bot_pr_cap',
    rule_type: 'open_pull_requests',
    measured: 8,
    threshold: 6,
    repository: 'acme/app',
    policy_revision: 3,
  },
});

function derive(inputs: Partial<AttentionInputs>) {
  return deriveAttentionItems({ now: NOW, ...inputs });
}

describe('governor hold attention items (#2542)', () => {
  it('raises one flow item per hold older than escalate_after_hours', () => {
    const { items } = derive({
      flowGovernor: {
        enabled: true,
        escalate_after_hours: 6,
        active_holds: [
          hold(hoursAgo(7)),
          { ...hold(hoursAgo(8)), flow_id: 'flow-2', flow_name: 'Docs sweep' },
        ],
      },
    });
    const held = items.filter((item) => item.id.startsWith('governor-hold:'));
    expect(held.map((item) => item.id)).to.have.members([
      'governor-hold:flow-1',
      'governor-hold:flow-2',
    ]);
    const first = held.find((item) => item.id === 'governor-hold:flow-1')!;
    expect(first.kind).to.equal('flow');
    expect(first.title).to.equal('Nightly triage');
    expect(first.fingerprint).to.equal(hoursAgo(7));
    expect(first.dismissable).to.equal(true);
    expect(first.href).to.equal('/console/flows/flow-1');
    expect(first.detail).to.contain('Held by bot_pr_cap');
    expect(first.detail).to.contain('(8 open pull requests, cap 6)');
  });

  it('raises nothing before escalate_after_hours has passed', () => {
    const { items } = derive({
      flowGovernor: {
        enabled: true,
        escalate_after_hours: 6,
        active_holds: [hold(hoursAgo(5))],
      },
    });
    expect(items.filter((item) => item.id.startsWith('governor-hold:'))).to.be
      .empty;
  });

  it('raises nothing when escalation is off (null)', () => {
    const { items } = derive({
      flowGovernor: {
        enabled: true,
        escalate_after_hours: null,
        active_holds: [hold(hoursAgo(72))],
      },
    });
    expect(items.filter((item) => item.id.startsWith('governor-hold:'))).to.be
      .empty;
  });

  it('raises nothing without a governor (fetch failed) or when the hold ends', () => {
    expect(derive({ flowGovernor: null }).items).to.be.empty;
    expect(
      derive({
        flowGovernor: {
          enabled: true,
          escalate_after_hours: 6,
          active_holds: [],
        },
      }).items
    ).to.be.empty;
  });

  it('stays dismissed for the same hold and returns for the next one', () => {
    const since = hoursAgo(7);
    const dismissal = {
      item_id: 'governor-hold:flow-1',
      fingerprint: since,
      reason: 'expected',
      snooze_until: null,
      created_at: hoursAgo(1),
    };
    const same = derive({
      flowGovernor: {
        enabled: true,
        escalate_after_hours: 6,
        active_holds: [hold(since)],
      },
      dismissals: [dismissal],
    });
    expect(same.items).to.be.empty;
    expect(same.dismissed.map((entry) => entry.item.id)).to.eql([
      'governor-hold:flow-1',
    ]);

    // The flow was released and held again: a new held_since, a new item.
    const next = derive({
      flowGovernor: {
        enabled: true,
        escalate_after_hours: 6,
        active_holds: [hold(hoursAgo(6.5))],
      },
      dismissals: [dismissal],
    });
    expect(next.items.map((item) => item.id)).to.eql(['governor-hold:flow-1']);
  });

  it('raises nothing while the governor is switched off', () => {
    const { items } = derive({
      flowGovernor: {
        enabled: false,
        escalate_after_hours: 6,
        active_holds: [hold(hoursAgo(72))],
      },
    });
    expect(items.filter((item) => item.id.startsWith('governor-hold:'))).to.be
      .empty;
  });
});
