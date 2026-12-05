import { expect } from '@open-wc/testing';

import {
  changePrecheckCheckType,
  defaultPrecheck,
  newPrecheckCheck,
  parseNameList,
  precheckDecidingRule,
  precheckDecisionLabel,
  precheckDecisionVariant,
  precheckDraftError,
  precheckItemLabel,
  precheckSkipLine,
} from './flow-precheck';

describe('flow-precheck', () => {
  it('names the rule that decided, in the engine order', () => {
    const checks = {
      stale_prs: { matched: true, count: 2 },
      main_red: { matched: false, count: 0 },
    };
    expect(
      precheckDecidingRule({ decision: 'run', run_if: 'any', checks })
    ).to.equal('run_if: any, and stale_prs matched.');
    expect(
      precheckDecidingRule({ decision: 'skip', run_if: 'all', checks })
    ).to.equal('run_if: all, and main_red did not match.');
    expect(
      precheckDecidingRule({
        decision: 'skip',
        run_if: 'any',
        checks: { main_red: { matched: false } },
      })
    ).to.equal('run_if: any, and no check matched.');
    expect(
      precheckDecidingRule({ decision: 'run', forced: true, checks: {} })
    ).to.contain('max_skip_hours');
    expect(
      precheckDecidingRule({
        decision: 'skip',
        reason: 'unchanged',
        checks,
      })
    ).to.contain('skip_unchanged');
    expect(
      precheckDecidingRule({
        decision: 'fail',
        precheck_error: { check: 'main_red', cause: 'rate_limited' },
      })
    ).to.equal(
      'Check "main_red" could not be read (rate limited); on_error: fail ended the run.'
    );
    expect(
      precheckDecidingRule({
        decision: 'run',
        precheck_error: { check: 'main_red', cause: 'timeout' },
      })
    ).to.contain('on_error: run started the run anyway');
  });

  it('keeps a skip and a run neutral; only a failed pre-check is red', () => {
    expect(precheckDecisionVariant('skip')).to.equal('neutral');
    expect(precheckDecisionVariant('run')).to.equal('neutral');
    expect(precheckDecisionVariant('fail')).to.equal('danger');
    expect(precheckDecisionLabel('skip', true)).to.equal('Would skip');
    expect(precheckDecisionLabel('run')).to.equal('Ran');
  });

  it('reads a folded skip as one line with its count', () => {
    const today = new Date();
    today.setHours(8, 0, 0, 0);
    const line = precheckSkipLine({
      status: 'SKIPPED',
      precheck_reason: 'nothing_to_do',
      precheck_skip_count: 22,
      precheck_first_skipped_at: today.toISOString(),
    });
    expect(line).to.match(/^Skipped 22 times since .+: nothing to do$/);
    expect(
      precheckSkipLine({
        status: 'SKIPPED',
        precheck_reason: 'unchanged',
        precheck_skip_count: 1,
      })
    ).to.equal('Skipped: unchanged since the last run');
    expect(precheckSkipLine({ status: 'SUCCEEDED' })).to.equal('');
  });

  it('validates a draft before it is sent', () => {
    const draft = defaultPrecheck();
    expect(precheckDraftError(draft)).to.equal(null);
    expect(precheckDraftError({ ...draft, checks: [] })).to.contain(
      'at least one check'
    );
    expect(
      precheckDraftError({
        ...draft,
        checks: [{ id: 'Bad Name', type: 'issues' }],
      })
    ).to.contain('Bad Name');
    expect(
      precheckDraftError({
        ...draft,
        checks: [
          { id: 'a', type: 'issues' },
          { id: 'a', type: 'issues' },
        ],
      })
    ).to.contain('Two checks');
    expect(precheckDraftError({ ...draft, applies_to: [] })).to.contain(
      'applies to'
    );
    const one = (patch: Record<string, unknown>) => ({
      ...draft,
      checks: [{ id: 'a', type: 'open_pull_requests', ...patch }],
    });
    expect(precheckDraftError(one({ idle_hours: 0.5 }))).to.equal(null);
    expect(precheckDraftError(one({ idle_hours: 0 }))).to.contain('idle hours');
    expect(precheckDraftError(one({ idle_hours: 8761 }))).to.contain('8760');
    expect(precheckDraftError(one({ since: { hours: 0 } }))).to.contain(
      'since'
    );
    expect(precheckDraftError(one({ since: 'last_run' }))).to.equal(null);
    expect(
      precheckDraftError(one({ exclude: { claim_max_age_hours: -2 } }))
    ).to.contain('claim age');
    expect(precheckDraftError(one({ min_count: 0 }))).to.contain('minimum');
    expect(precheckDraftError(one({ max_items: 1.5 }))).to.contain(
      'most items'
    );
    expect(precheckDraftError(one({ max_items: 50 }))).to.equal(null);
    expect(precheckDraftError({ ...draft, max_skip_hours: 0 })).to.contain(
      'Run anyway after'
    );
    expect(precheckDraftError({ ...draft, max_skip_hours: null })).to.equal(
      null
    );
  });

  it('gives a new check an unused id and drops keys a new type refuses', () => {
    const first = newPrecheckCheck('issues', []);
    expect(first).to.deep.equal({ id: 'issues', type: 'issues' });
    expect(newPrecheckCheck('issues', [first]).id).to.equal('issues_2');
    expect(
      changePrecheckCheckType(
        {
          id: 'x',
          type: 'issues',
          milestone: '1.1.0',
          max_items: 5,
          repositories: ['acme/app'],
        },
        'default_branch_ci'
      )
    ).to.deep.equal({
      id: 'x',
      type: 'default_branch_ci',
      max_items: 5,
      repositories: ['acme/app'],
    });
  });

  it('parses comma lists and labels items', () => {
    expect(parseNameList(' a, ,b ,c ')).to.deep.equal(['a', 'b', 'c']);
    expect(
      precheckItemLabel({ number: 101, title: 'Fix login redirect' })
    ).to.equal('#101 Fix login redirect');
    expect(precheckItemLabel({ name: 'lint' })).to.equal('lint');
  });
});
