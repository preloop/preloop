import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';
import './execution-platform-review';
import type { ExecutionPlatformReview } from './execution-platform-review';
import type { PlatformReviewRecord } from '../utils/platform-review';

const SHA = 'a'.repeat(40);

const record = (
  extra: Partial<PlatformReviewRecord> = {}
): PlatformReviewRecord => ({
  status: 'posted',
  reason: null,
  head_sha: SHA,
  review: 'posted',
  review_id: '11',
  review_action: 'comment',
  review_reason: null,
  commit_status: 'failure',
  status_context: 'preloop/review',
  status_reason: null,
  posted_at: '2026-11-13T10:00:00Z',
  attempts: 1,
  retry_scheduled: false,
  pull_request_url: 'https://github.com/acme/api/pull/7',
  review_url: 'https://github.com/acme/api/pull/7#pullrequestreview-11',
  commit_url: `https://github.com/acme/api/commit/${SHA}`,
  ...extra,
});

describe('execution-platform-review', () => {
  let sandbox: SinonSandbox;
  let respond: () => Response;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    respond = () =>
      new Response(
        JSON.stringify({ execution_id: 'e1', platform_review: record() })
      );
    sandbox.stub(window, 'fetch').callsFake(async () => respond());
  });

  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
  });

  const mount = (
    value: PlatformReviewRecord | null,
    canPublish = true,
    finished = true
  ) =>
    fixture<ExecutionPlatformReview>(
      html`<execution-platform-review
        .executionId=${'e1'}
        .record=${value}
        .canPublish=${canPublish}
        .finished=${finished}
      ></execution-platform-review>`
    );

  const q = (element: Element, selector: string): any =>
    element.shadowRoot!.querySelector(selector);

  it('links a review posted as incomplete without calling it a review', async () => {
    const element = await mount(
      record({
        status: 'status_only',
        reason: 'run_not_succeeded',
        review: 'incomplete',
        commit_status: 'error',
      })
    );
    expect(q(element, 'sl-badge').textContent).to.contain(
      'Posted as incomplete'
    );
    const link = q(element, '[data-link="review"]');
    expect(link.href).to.equal(record().review_url);
    expect(link.textContent).to.contain('not counted as a review');
    expect(q(element, '[data-action="publish"]')).to.equal(null);
  });

  it('renders the source of each admitted review', async () => {
    const eventRun = await mount(record({ source: 'tracker_event' }));
    expect(q(eventRun, '[data-source]').textContent.trim()).to.equal(
      'Started by a pull request event'
    );
    const recovery = await mount(record({ source: 'operator_recovery' }));
    expect(q(recovery, '[data-source]').textContent.trim()).to.equal(
      'GitHub App review recovered by an operator'
    );
    const automatic = await mount(
      record({ source: 'operator_recovery', recovery: 'automatic' })
    );
    expect(q(automatic, '[data-source]').textContent.trim()).to.equal(
      'GitHub App review recovered by Preloop after a runner failure'
    );
    const ciRun = await mount(record({ source: 'restricted_ci' }));
    expect(q(ciRun, '[data-source]').textContent.trim()).to.equal(
      'Started by a restricted CI identity'
    );
  });

  it('renders nothing without a record', async () => {
    const element = await mount(null);
    expect(q(element, '[data-platform-review]')).to.equal(null);
  });

  it('describes publication without claiming a review while posting', async () => {
    const element = await mount(
      record({
        status: 'publishing',
        review: null,
        review_id: null,
        review_action: null,
        review_url: null,
        commit_status: null,
        commit_url: null,
        posted_at: null,
      })
    );
    expect(q(element, 'h2').textContent).to.equal('Pull request publication');
    expect(q(element, '[data-state]').textContent.trim()).to.equal('Posting');
    expect(element.shadowRoot!.textContent).to.include('Not posted yet');
    expect(q(element, '[data-link="review"]')).to.equal(null);
    expect(q(element, '[data-action="publish"]')).to.equal(null);
  });

  it('links the posted review, the status and the pull request', async () => {
    const element = await mount(record());
    expect(q(element, 'h2').textContent).to.equal('Pull request publication');
    expect(q(element, '[data-state]').textContent.trim()).to.equal('Posted');
    expect(q(element, '[data-link="review"]').getAttribute('href')).to.equal(
      record().review_url
    );
    expect(q(element, '[data-link="status"]').textContent).to.contain(
      'preloop/review: failure'
    );
    expect(
      q(element, '[data-link="pull_request"]').getAttribute('rel')
    ).to.contain('noopener');
    // Nothing to publish once everything is posted.
    expect(q(element, '[data-action="publish"]')).to.equal(null);
  });

  it('explains a review skipped because the head moved', async () => {
    const element = await mount(
      record({
        status: 'skipped',
        reason: 'head_moved',
        review: 'skipped',
        review_reason: 'head_moved',
        review_url: null,
      })
    );
    expect(q(element, '[data-state]').textContent).to.contain('head moved');
    expect(q(element, '[data-reason]').textContent).to.contain('newer commit');
    expect(q(element, '[data-link="review"]')).to.equal(null);
  });

  it('states a missing status permission and publishes again', async () => {
    const failed = record({
      status: 'failed',
      reason: 'statuses_permission_missing',
      commit_status: null,
      status_reason: 'statuses_permission_missing',
      commit_url: null,
    });
    const element = await mount(failed);
    expect(q(element, '[data-reason]').textContent).to.contain(
      'Commit statuses: Read and write'
    );
    let updated: any = null;
    element.addEventListener('platform-review-updated', (e: Event) => {
      updated = (e as CustomEvent).detail.record;
    });
    q(element, '[data-action="publish"]').click();
    await new Promise((resolve) => setTimeout(resolve, 20));
    await element.updateComplete;
    const call = (window.fetch as sinon.SinonStub).lastCall;
    expect(String(call.args[0])).to.contain(
      '/flows/executions/e1/platform-review'
    );
    expect(call.args[1].method).to.equal('POST');
    expect(updated.status).to.equal('posted');
    expect(q(element, '[data-state]').textContent.trim()).to.equal('Posted');
  });

  for (const changed of [
    'wrong reply',
    'different run',
    'lost permission',
    'detached',
  ]) {
    it('does not apply a late review after ' + changed, async () => {
      const failed = record({ status: 'failed' });
      let finish!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => (finish = resolve));
      (window.fetch as sinon.SinonStub).returns(pending);
      const element = await mount(failed);
      const updated = sinon.spy();
      element.addEventListener('platform-review-updated', updated);
      q(element, '[data-action="publish"]').click();
      await waitUntil(() => (window.fetch as sinon.SinonStub).called);
      if (changed === 'different run') element.executionId = 'e2';
      if (changed === 'lost permission') element.canPublish = false;
      if (changed === 'detached') element.remove();
      finish(
        Response.json({
          execution_id: changed === 'wrong reply' ? 'e2' : 'e1',
          platform_review: record(),
        })
      );
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(updated.called).to.be.false;
      expect(element.record).to.equal(failed);
    });
  }

  it('shows the refusal reason when publishing is refused', async () => {
    respond = () =>
      new Response(
        JSON.stringify({
          detail: { code: 'platform_review_disabled', message: 'x' },
        }),
        { status: 409 }
      );
    const element = await mount(record({ status: 'failed' }));
    q(element, '[data-action="publish"]').click();
    await new Promise((resolve) => setTimeout(resolve, 20));
    await element.updateComplete;
    expect(q(element, '[data-error]').textContent).to.contain(
      'Posting was turned off on the flow'
    );
  });

  it('hides Publish again from viewers who may not edit flows', async () => {
    const element = await mount(record({ status: 'failed' }), false);
    expect(q(element, '[data-action="publish"]')).to.equal(null);
  });

  it('hides Publish again while the run is still going', async () => {
    const element = await mount(record({ status: 'pending' }), true, false);
    expect(q(element, '[data-state]').textContent.trim()).to.equal(
      'Not posted yet'
    );
    expect(q(element, '[data-action="publish"]')).to.equal(null);
  });

  it('shows an evidence refusal and the counts, with no evidence text', async () => {
    const element = await mount(
      record({
        status: 'skipped',
        review: 'skipped',
        review_reason: 'evidence_incomplete',
        reason: 'evidence_incomplete',
        commit_status: 'error',
        tool_evidence: {
          gateway_requests: 2,
          missing_records: 1,
          records: 1,
          incomplete_records: 1,
          masking_only_records: 0,
          masking_by_rule: { sk_key: 1 },
        },
      })
    );
    const text = element.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('not complete enough');
    const evidence = q(element, '[data-tool-evidence]').textContent!.replace(
      /\s+/g,
      ' '
    );
    expect(evidence).to.contain('2 model requests');
    expect(evidence).to.contain('1 missing');
    expect(q(element, '[data-masking-rules]').textContent).to.contain(
      'sk_key: 1'
    );
    expect(text).to.not.contain('sk-');
  });
});
