import { expect } from '@open-wc/testing';
import {
  canPublishAgain,
  platformReviewPrerequisites,
  prerequisitesMet,
  publicationSummary,
  reasonText,
  verdictEnum,
  type PlatformReviewRecord,
} from './platform-review';

const SCHEMA = {
  type: 'object',
  required: ['verdict'],
  properties: { verdict: { type: 'string', enum: ['pass', 'fail'] } },
};

const APP = { id: 't1', tracker_type: 'github', auth_type: 'github_app' };

const flow = (extra: Record<string, unknown> = {}) => ({
  git_clone_config: {
    publication_mode: 'read_only',
    repositories: [{ tracker_id: 't1', identifier: 'acme/api' }],
  },
  result_schema: SCHEMA,
  validate_result: true,
  ...extra,
});

const record = (
  extra: Partial<PlatformReviewRecord> = {}
): PlatformReviewRecord => ({
  status: 'posted',
  reason: null,
  head_sha: 'a'.repeat(40),
  review: 'posted',
  review_id: '11',
  review_action: 'comment',
  review_reason: null,
  commit_status: 'failure',
  status_context: 'preloop/review',
  status_reason: null,
  posted_at: null,
  attempts: 1,
  retry_scheduled: false,
  ...extra,
});

describe('platform review helpers', () => {
  it('reads the verdict enum only when it is required and closed', () => {
    expect(verdictEnum(SCHEMA)).to.deep.equal(['pass', 'fail']);
    expect(verdictEnum({ ...SCHEMA, required: [] })).to.equal(null);
    expect(
      verdictEnum({ ...SCHEMA, properties: { verdict: { type: 'string' } } })
    ).to.equal(null);
    expect(verdictEnum(null)).to.equal(null);
    // Same value rule as the server: a value it would refuse is no enum.
    expect(
      verdictEnum({
        ...SCHEMA,
        properties: { verdict: { type: 'string', enum: ['pass', 'pass!'] } },
      })
    ).to.equal(null);
    expect(verdictEnum([])).to.equal(null);
  });

  it('passes every check it can make for a ready flow', () => {
    const checks = platformReviewPrerequisites(flow(), [APP]);
    expect(prerequisitesMet(checks)).to.equal(true);
    // The App permissions cannot be read from Preloop: stated, not guessed.
    const permissions = checks.find((c) => c.id === 'app_permissions')!;
    expect(permissions.ok).to.equal(null);
    expect(permissions.reason).to.contain('Pull requests: Read and write');
    expect(permissions.reason).to.contain('Commit statuses: Read and write');
  });

  it('names the exact reason for each missing prerequisite', () => {
    const off = platformReviewPrerequisites(flow({ validate_result: false }), [
      APP,
    ]);
    expect(off.find((c) => c.id === 'validate_result')!.reason).to.contain(
      'Validate result is off'
    );
    const noSchema = platformReviewPrerequisites(
      flow({ result_schema: null }),
      [APP]
    );
    expect(noSchema.find((c) => c.id === 'verdict_enum')!.ok).to.equal(false);
    const pat = platformReviewPrerequisites(flow(), [
      { ...APP, auth_type: 'api_token' },
    ]);
    const app = pat.find((c) => c.id === 'github_app')!;
    expect(app.ok).to.equal(false);
    expect(app.reason).to.contain('acme/api uses a personal access token');
    const gitlab = platformReviewPrerequisites(flow(), [
      { ...APP, tracker_type: 'gitlab' },
    ]);
    expect(gitlab.find((c) => c.id === 'github_app')!.reason).to.contain(
      'GitHub only'
    );
    expect(prerequisitesMet(pat)).to.equal(false);
  });

  it('says it could not check connections when trackers failed to load', () => {
    const checks = platformReviewPrerequisites(flow(), null);
    expect(checks.find((c) => c.id === 'github_app')!.ok).to.equal(null);
  });

  it('summarises posted, head moved and a missing status permission', () => {
    expect(publicationSummary(record()).label).to.equal('Posted');
    const moved = publicationSummary(
      record({ status: 'skipped', reason: 'head_moved' })
    );
    expect(moved.label).to.equal('Skipped: head moved');
    expect(moved.detail).to.contain('newer commit');
    const failed = publicationSummary(
      record({ status: 'failed', reason: 'statuses_permission_missing' })
    );
    expect(failed.variant).to.equal('danger');
    expect(failed.detail).to.contain('Commit statuses: Read and write');
    const mismatch = publicationSummary(
      record({
        status: 'failed',
        reason: 'readback_mismatch',
        readback_check: 'review_body',
      })
    );
    expect(mismatch.detail).to.contain('review_body');
    expect(reasonText('some_new_code')).to.equal('some new code');
  });

  it('never calls a status without a review posted', () => {
    const incomplete = publicationSummary(
      record({
        status: 'status_only',
        reason: 'run_not_succeeded',
        review: 'skipped',
        commit_status: 'error',
      })
    );
    expect(incomplete.label).to.equal('Status only, no review');
    expect(incomplete.variant).to.equal('warning');
    expect(incomplete.detail).to.contain('did not succeed');
    expect(
      publicationSummary(
        record({ status: 'status_only', reason: 'head_moved' })
      ).label
    ).to.equal('Status only: head moved');
    expect(canPublishAgain(record({ status: 'status_only' }))).to.equal(false);
  });

  it('says posted as incomplete, never posted, for an unfinished review', () => {
    for (const status of ['status_only', 'skipped']) {
      const unfinished = record({
        status,
        reason: 'run_not_succeeded',
        review: 'incomplete',
      });
      const summary = publicationSummary(unfinished);
      expect(summary.label).to.equal('Posted as incomplete');
      expect(summary.variant).to.equal('warning');
      expect(summary.detail).to.contain('does not count as a review');
      expect(canPublishAgain(unfinished)).to.equal(false);
    }
    // The status could not be set: the failure is what a person must act on.
    const failed = record({ status: 'failed', review: 'incomplete' });
    expect(publicationSummary(failed).label).to.equal('Failed');
    expect(canPublishAgain(failed)).to.equal(true);
  });

  it('offers to publish again unless posted or in progress', () => {
    expect(canPublishAgain(record())).to.equal(false);
    expect(canPublishAgain(record({ status: 'publishing' }))).to.equal(false);
    expect(canPublishAgain(record({ status: 'failed' }))).to.equal(true);
    expect(canPublishAgain(record({ status: 'pending' }))).to.equal(true);
  });
});

describe('pending publication reasons', () => {
  it('says the attempt waits for tool evidence to settle', () => {
    const summary = publicationSummary(
      record({ status: 'pending', reason: 'evidence_settling' })
    );
    expect(summary.label).to.equal('Not posted yet');
    expect(summary.detail).to.equal(reasonText('evidence_settling'));
    expect(summary.detail).to.contain('tool evidence');
  });

  it('keeps the plain pending sentence without a reason', () => {
    const summary = publicationSummary(
      record({ status: 'pending', reason: null })
    );
    expect(summary.detail).to.equal('Preloop posts when the run finishes.');
  });
});

describe('automatic recovery publication reasons', () => {
  it('explains sweep pickup and displays its fallback deadline', () => {
    const due = '2026-01-01T12:00:00Z';
    const summary = publicationSummary(
      record({ status: 'pending', reason: 'awaiting_sweep', due_at: due })
    );
    expect(summary.detail).to.contain('automatic recovery');
    expect(summary.detail).to.contain(new Date(due).toLocaleString());
  });

  it('distinguishes manual posting from runs excluded from recovery', () => {
    expect(reasonText('manual_publish_required')).to.contain('manual posting');
    expect(reasonText('explicit_publish_required')).to.contain(
      'outside automatic recovery'
    );
  });
});
