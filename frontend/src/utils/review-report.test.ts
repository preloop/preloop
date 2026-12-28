import { expect, fixture, html } from '@open-wc/testing';
import { renderReviewReport, reviewReport } from './review-report';

const finding = {
  severity: 'high',
  title: 'Retry pays twice',
  file: 'src/pay.ts',
  line: 9,
  status: 'open',
};

async function shown(result: unknown): Promise<string> {
  const node = await fixture(
    html`<div>
      ${renderReviewReport(
        reviewReport(result)!,
        'https://example.com/example/api/pull/7'
      )}
    </div>`
  );
  return node.textContent!.replace(/\s+/g, ' ').trim();
}

describe('review report', () => {
  it('leaves runs that are not reviews alone', () => {
    expect(reviewReport(null)).to.equal(null);
    expect(reviewReport({ summary: 'Done', findings: [finding] })).to.equal(
      null
    );
  });

  it('takes the verdict from the posted review before the claim', () => {
    const verdict = (posted: object, action = 'approve') =>
      reviewReport({ review_action: action, review_publication: posted })!
        .verdict;
    expect(
      verdict({ status: 'published', review_action: 'request_changes' })
    ).to.equal('Changes requested');
    expect(verdict({ status: 'not_published' })).to.equal(
      'Approved, but not posted'
    );
    expect(verdict({ status: 'not_published' }, '')).to.equal(
      'No review posted'
    );
    expect(verdict({ status: 'already_reviewed' })).to.equal(
      'This commit already had a review'
    );
    expect(verdict({ status: 'unverified' }, '')).to.equal(
      'No verdict recorded'
    );
  });

  it('lists stored findings and says how many are missing', async () => {
    const review = { review_action: 'request_changes', findings: [finding] };
    const all = await shown({ ...review, findings_count: 1 });
    expect(all).to.contain('Changes requested · 1 finding');
    expect(all).to.contain('high · Retry pays twice · src/pay.ts:9 · open');
    expect(all).not.to.contain('stored');
    expect(await shown({ ...review, findings_count: 3 })).to.contain(
      'The run reported 3 findings, and stored 1 here. Open the pull request'
    );
  });

  it('adds nothing to a review without findings', async () => {
    expect(
      await shown({ review_action: 'approve', findings_count: 0 })
    ).to.equal('Approved · no findings');
  });
});
