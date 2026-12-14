import { expect, fixture, html } from '@open-wc/testing';

import { renderPrecheckSkipLine } from './execution-presentation';
import {
  governorDraftError,
  governorHeldLine,
  governorMeasureText,
  newGovernorRule,
  shortTime,
} from './flow-governor';
import {
  precheckDecidingRule,
  precheckDraftError,
  precheckSkipLine,
} from './flow-precheck';

const HELD_SUMMARY = 'Held by bot_pr_cap: 8 open pull requests, cap 6';

describe('flow-governor', () => {
  it('pre-fills new rules with the recommended values and unique ids', () => {
    const prs = newGovernorRule('open_pull_requests', []);
    expect(prs).to.deep.equal({
      id: 'bot_pr_cap',
      type: 'open_pull_requests',
      authors: { include: ['preloop[bot]'], exclude: [] },
      include_drafts: false,
      min_count: 6,
    });
    expect(newGovernorRule('open_pull_requests', [prs]).id).to.equal(
      'bot_pr_cap_2'
    );
    expect(newGovernorRule('default_branch_ci', [])).to.include({
      state: 'failing',
      required_only: true,
    });
    expect(newGovernorRule('ci_queue', [])).to.include({
      max_queued: 20,
      max_oldest_minutes: 30,
    });
  });

  it('refuses drafts the server would refuse', () => {
    const rule = newGovernorRule('open_pull_requests', []);
    const ok = { enabled: true, escalate_after_hours: 6, rules: [rule] };
    expect(governorDraftError(ok)).to.equal(null);
    expect(governorDraftError({ ...ok, escalate_after_hours: null })).to.equal(
      null
    );
    expect(governorDraftError({ ...ok, rules: [] })).to.contain(
      'at least one rule'
    );
    expect(governorDraftError({ ...ok, enabled: false, rules: [] })).to.equal(
      null
    );
    expect(governorDraftError({ ...ok, rules: [rule, rule] })).to.contain(
      'Two rules'
    );
    expect(
      governorDraftError({ ...ok, rules: [{ ...rule, min_count: 51 }] })
    ).to.contain('1 to 50');
    expect(
      governorDraftError({
        ...ok,
        rules: [
          {
            ...newGovernorRule('ci_queue', []),
            max_queued: null,
            max_oldest_minutes: null,
          },
        ],
      })
    ).to.contain('set a queued run limit');
    expect(
      governorDraftError({
        ...ok,
        rules: Array.from({ length: 9 }, (_, n) => ({ ...rule, id: `r${n}` })),
      })
    ).to.contain('at most 8');
  });

  it('describes what a hold measured', () => {
    expect(
      governorMeasureText({
        rule_type: 'open_pull_requests',
        measured: 8,
        threshold: 6,
      })
    ).to.equal('8 open pull requests, cap 6');
    expect(
      governorMeasureText({
        rule_type: 'ci_queue',
        measured: 24,
        threshold: 20,
      })
    ).to.equal('24 queued, cap 20');
    expect(
      governorMeasureText({
        rule_type: 'default_branch_ci',
        measured: 'failing',
      })
    ).to.equal('CI failing');
    expect(governorMeasureText(null)).to.equal('');
  });

  it('reads a held row as "Held by <rule> since <time> (<measure>)"', () => {
    const since = new Date();
    since.setHours(9, 10, 0, 0);
    const time = shortTime(since.toISOString());
    expect(
      governorHeldLine({
        governor: {
          held_by: 'bot_pr_cap',
          rule_type: 'open_pull_requests',
          measured: 8,
          threshold: 6,
        },
        since: since.toISOString(),
      })
    ).to.equal(
      `Held by bot_pr_cap since ${time} (8 open pull requests, cap 6)`
    );
    // A list row has only the summary; the rule and measure come from it.
    expect(
      governorHeldLine({ summary: HELD_SUMMARY, since: since.toISOString() })
    ).to.equal(
      `Held by bot_pr_cap since ${time} (8 open pull requests, cap 6)`
    );
  });
});

describe('flow-precheck with the governor', () => {
  it('allows a pre-check without checks only when it obeys the governor', () => {
    expect(precheckDraftError({ checks: [] })).to.contain('at least one check');
    expect(precheckDraftError({ checks: [], governor: 'exempt' })).to.contain(
      'at least one check'
    );
    expect(precheckDraftError({ checks: [], governor: 'obey' })).to.equal(null);
  });

  it('renders a held skip row with the hold line and no repeated summary', async () => {
    const row = {
      status: 'SKIPPED',
      start_time: '2026-09-02T09:10:00Z',
      precheck_reason: 'held',
      precheck_skip_count: 4,
      precheck_first_skipped_at: '2026-09-02T09:10:00Z',
      precheck_summary: HELD_SUMMARY,
    };
    expect(precheckSkipLine(row)).to.match(
      /^Held by bot_pr_cap since .+ \(8 open pull requests, cap 6\)$/
    );
    const el = await fixture(html`<div>${renderPrecheckSkipLine(row)}</div>`);
    const line = el.querySelector('[data-precheck-skip]')!;
    expect(line.hasAttribute('data-precheck-held')).to.equal(true);
    expect(line.querySelector('.precheck-skip-summary')).to.equal(null);
    expect(line.textContent).to.contain('Held by bot_pr_cap');
  });

  it('keeps nothing_to_do skips as they were', () => {
    expect(
      precheckSkipLine({ status: 'SKIPPED', precheck_reason: 'nothing_to_do' })
    ).to.equal('Skipped: nothing to do');
  });

  it('names the governor rule that decided a held run, whatever the type', () => {
    expect(
      precheckDecidingRule({
        decision: 'skip',
        reason: 'held',
        governor: {
          held_by: 'bot_pr_cap',
          rule_type: 'open_pull_requests',
          measured: 8,
          threshold: 6,
        },
      })
    ).to.equal(
      'the account governor: rule bot_pr_cap held the run (8 open pull requests, cap 6).'
    );
    // On other decisions precheck.governor is the "obey"/"exempt" string.
    expect(
      precheckDecidingRule({
        decision: 'skip',
        reason: 'held',
        governor: 'obey',
      })
    ).to.equal('the account governor: its policy held the run.');
  });
});
