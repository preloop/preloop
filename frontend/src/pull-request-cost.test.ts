import { expect } from '@open-wc/testing';
import { render } from 'lit';
import { caseLines, subtotal, type PullDetail } from './pull-request-cost';

const part = { amount: 1, count: 1 };

function detail(over: Partial<PullDetail>): PullDetail {
  return {
    key: 'example/app#7',
    url: 'https://example.com/example/app/pull/7',
    repository: 'example/app',
    number: '7',
    state: 'open',
    amount: 2.77,
    status: 'Partial',
    share: null,
    unpriced_requests: 1,
    is_review: false,
    parts: { review: part, runs: part, sessions: part },
    contributors: [],
    contributors_more: 0,
    ...over,
  };
}

function words(value: PullDetail): string {
  const box = document.createElement('div');
  render(caseLines(value), box);
  return box.textContent!.replace(/\s+/g, ' ').trim();
}

describe('pull request cost sentences', () => {
  it('ends an estimate with one full stop', () => {
    expect(words(detail({}))).to.contain('$2.77 est. 1 request had no price.');
    expect(words(detail({ amount: null, unpriced_requests: 3 }))).to.contain(
      'Unpriced. 3 requests had no price.'
    );
  });

  it('ends a known total with one full stop', () => {
    const average = {
      mean: null,
      median: null,
      p90: null,
      counted: 1,
      of: 4,
      subtotal: 2.5,
      left_out: {},
    };
    expect(subtotal(average, 'pull requests')).to.match(/\$2\.50 est\.$/);
  });
});
