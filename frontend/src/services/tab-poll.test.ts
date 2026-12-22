import { expect } from '@open-wc/testing';
import { tabPoll } from './tab-poll';

describe('concurrent console polls', () => {
  afterEach(() => localStorage.removeItem('accessToken'));
  it('shares an overlapping read across six listeners', async () => {
    localStorage.setItem('accessToken', 'sample-a');
    let reads = 0;
    const run = () =>
      tabPoll('runner-notices', async () => {
        reads++;
        await new Promise((resolve) => setTimeout(resolve, 150));
        return ['notice'];
      });
    const results = await Promise.all(Array.from({ length: 6 }, run));
    expect(reads).to.equal(1);
    expect(results.every((result) => result[0] === 'notice')).to.equal(true);
  });
  it('does not retry a rejected leader request', async () => {
    localStorage.setItem('accessToken', 'sample-b');
    let reads = 0;
    const result = await tabPoll('bypass', async () => {
      reads++;
      throw new Error('failed');
    }).catch(() => null);
    expect(result).to.equal(null);
    expect(reads).to.equal(1);
  });
});
