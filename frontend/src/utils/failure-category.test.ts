import { expect, fixture, html } from '@open-wc/testing';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';

import {
  FAILURE_CATEGORY_META,
  failureCategoryBreakdown,
  failureCategoryChipLabel,
  failureCategoryCounts,
  failureCategoryLabel,
  failureCategoryTooltip,
  plainFailure,
  renderFailureCategoryChip,
  runCause,
} from './failure-category';
import { errorHeadline } from './attention';

describe('failure-category', () => {
  it('names no internal config keys in its tooltips (#2817)', () => {
    for (const meta of Object.values(FAILURE_CATEGORY_META)) {
      expect(meta.tooltip).not.to.match(/agent_config/);
    }
  });

  it('covers publication failures after a successful push', () => {
    expect(failureCategoryChipLabel('publication_failed')).to.equal(
      'Publication failed'
    );
    const tooltip = failureCategoryTooltip('publication_failed');
    expect(tooltip).to.include('pull or merge request');
    expect(tooltip).not.to.include('refused the push');
  });

  it('covers the vocabulary the server stores', () => {
    expect(Object.keys(FAILURE_CATEGORY_META)).to.have.members([
      'flow_config',
      'agent_reported_failure',
      'agent_tool_loop',
      'orchestrator_error',
      'execution_error',
      'model_policy',
      'runner_unavailable',
      'ci_authorization',
      'runner_conflict',
      'runner_error',
      'launch_payload_too_large',
      'model_transient',
      'model_auth',
      'provider_billing',
      'budget_exceeded',
      'default_limit_reached',
      'repeated_upstream_failure',
      'model_quota',
      'model_config',
      'no_confirmation',
      'context_truncated_suspected',
      'agent_no_progress',
      'publication_missing',
      'publication_failed',
      'result_schema_invalid',
      'result_selection_failed',
      'repository_access',
      'review_binding_mismatch',
      'review_not_inspected',
      'review_degenerate',
      'review_not_posted',
      'tool_error',
      'agent_error',
      'model_stream_idle',
      'approval_denied',
      'approval_timeout',
      'approval_unavailable',
      'hook_binding_invalid',
      'resume_failed',
      'gateway_bypassed',
      'timeout',
      'cancelled',
      'unknown',
    ]);
  });

  it('names the exact limit the server found, with its own tooltip', () => {
    const run = {
      failure_category: 'budget_exceeded',
      failure_cause: 'limit_turns',
    };
    expect(failureCategoryChipLabel(runCause(run))).to.equal(
      'Turn limit reached'
    );
    // An older server sends the category alone.
    expect(runCause({ failure_category: 'timeout' })).to.equal('timeout');
    expect(runCause({})).to.equal(null);
    for (const cause of [
      'limit_turns',
      'limit_tokens',
      'limit_spend',
      'limit_hosted',
      'limit_unpriced',
      'limit_budget',
      'limit_unknown',
      'provider_rate_limit',
      'out_of_memory',
    ])
      expect(failureCategoryTooltip(cause), cause).not.to.contain(
        'does not have a description'
      );
  });

  it('says a review that was not posted in words, and keeps other errors', () => {
    expect(plainFailure('review_publication_incomplete: no_receipt')).to.equal(
      'The run finished without posting its review on the pull request.'
    );
    expect(
      plainFailure('review_publication_incomplete: something_new')
    ).to.equal('The review was not posted.');
    expect(
      errorHeadline('review_publication_incomplete: no_receipt')
    ).to.not.contain('_');
    expect(plainFailure('Model refused the key')).to.equal(
      'Model refused the key'
    );
  });

  it('gives every category a one line tooltip', () => {
    for (const [key, meta] of Object.entries(FAILURE_CATEGORY_META)) {
      expect(meta.tooltip, key).to.have.length.greaterThan(20);
      expect(meta.tooltip, key).to.not.contain('\n');
      // House rule: no em dashes in anything a person reads.
      expect(meta.tooltip, key).to.not.contain('—');
      expect(meta.label, key).to.equal(meta.label.toLowerCase());
    }
  });

  it('humanises a known category', () => {
    expect(failureCategoryLabel('model_transient')).to.equal('model transient');
    expect(failureCategoryChipLabel('no_confirmation')).to.equal(
      'No confirmation'
    );
  });

  it('humanises a category it has never seen rather than dropping it', () => {
    expect(failureCategoryLabel('quantum_flux')).to.equal('quantum flux');
    expect(failureCategoryTooltip('quantum_flux')).to.contain('quantum flux');
  });

  it('says nothing at all when the field is absent', () => {
    expect(failureCategoryLabel(null)).to.equal('');
    expect(failureCategoryLabel(undefined)).to.equal('');
    expect(failureCategoryLabel('  ')).to.equal('');
    expect(failureCategoryTooltip(null)).to.equal('');
    expect(failureCategoryChipLabel(null)).to.equal('');
  });

  it('counts categories, most common first', () => {
    expect(
      failureCategoryCounts([
        'model_transient',
        'no_confirmation',
        'model_transient',
        'model_transient',
        'no_confirmation',
        null,
      ])
    ).to.deep.equal([
      { category: 'model_transient', count: 3 },
      { category: 'no_confirmation', count: 2 },
    ]);
  });

  it('breaks a count of failures into what it is made of', () => {
    expect(
      failureCategoryBreakdown([
        'model_transient',
        'model_transient',
        'model_transient',
        'no_confirmation',
        'no_confirmation',
      ])
    ).to.equal('3 model transient, 2 no confirmation');
  });

  it('breaks ties by the vocabulary order, not by insertion', () => {
    expect(failureCategoryBreakdown(['timeout', 'runner_conflict'])).to.equal(
      '1 runner conflict, 1 timeout'
    );
  });

  it('names a run that never edited anything', () => {
    // The distinction #851 exists for: "tried and could not" is not the
    // same failure as "never started", and the console must say which.
    expect(failureCategoryChipLabel('agent_no_progress')).to.equal(
      'Agent no progress'
    );
    expect(failureCategoryTooltip('agent_no_progress')).to.contain(
      'never changed a file'
    );
  });

  it('has an empty breakdown when nothing carries a category', () => {
    expect(failureCategoryBreakdown([null, undefined, ''])).to.equal('');
  });

  it('renders a soft neutral chip with its tooltip', async () => {
    const el = await fixture(
      html`<div>${renderFailureCategoryChip('runner_conflict')}</div>`
    );
    const badge = el.querySelector('sl-badge');
    expect(badge).to.exist;
    expect(badge?.getAttribute('variant')).to.equal('neutral');
    expect(badge?.classList.contains('chip')).to.be.true;
    // Red is stated once, in the status pill this chip sits after.
    expect(badge?.classList.contains('solid')).to.be.false;
    expect(badge?.textContent?.trim()).to.equal('Runner conflict');
    const tooltip = el.querySelector('sl-tooltip');
    expect(tooltip?.getAttribute('content')).to.contain('same name');
  });

  it('labels a provider billing refusal and never promises a retry', () => {
    expect(failureCategoryChipLabel('provider_billing')).to.equal(
      'Provider billing'
    );
    const tooltip = failureCategoryTooltip('provider_billing');
    expect(tooltip).to.contain('billing or quota');
    expect(tooltip).to.contain('topped up');
    expect(tooltip).to.not.contain('usually works on a retry');
  });

  it('drops the model transient retry promise when the page saw a 4xx', () => {
    expect(failureCategoryTooltip('model_transient')).to.contain(
      'usually works on a retry'
    );
    const doubtful = failureCategoryTooltip('model_transient', {
      retryDoubtful: true,
    });
    expect(doubtful).to.not.contain('usually works on a retry');
    expect(doubtful).to.contain('4xx');
  });

  it('renders nothing when the run carries no category', async () => {
    const el = await fixture(
      html`<div>${renderFailureCategoryChip(undefined)}</div>`
    );
    expect(el.querySelector('sl-badge')).to.not.exist;
  });
});
