import sinon from 'sinon';
import { expect, waitUntil } from '@open-wc/testing';
import { tabPoll } from './tab-poll';

describe('concurrent console polls', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  const token = (sub: string, exp: number) =>
    'x.' +
    btoa(JSON.stringify({ sub, account_id: 'a', sid: 'same', exp })) +
    '.x';
  it('shares an overlapping read across six listeners', async () => {
    localStorage.setItem('accessToken', token('user', 1));
    const lock = sinon.spy(navigator.locks, 'request');
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let reads = 0;
    const run = () =>
      tabPoll('runner-notices', async () => {
        reads++;
        await gate;
        return ['notice'];
      });
    const pending = Promise.all(Array.from({ length: 6 }, run));
    await waitUntil(() => lock.callCount === 6);
    localStorage.setItem('accessToken', token('user', 2));
    release();
    const results = await pending;
    expect(reads).to.equal(1);
    expect(results.every((result) => result[0] === 'notice')).to.equal(true);
  });
  it('rejects a read completed after an identity switch', async () => {
    localStorage.setItem('accessToken', token('user', 1));
    const result = await tabPoll('bypass', async () => {
      localStorage.setItem('accessToken', token('other', 2));
      return 'stale';
    }).catch(() => null);
    expect(result).to.equal(null);
  });

  it('falls back after two seconds without a broadcast', async () => {
    localStorage.setItem('accessToken', 'sample-timeout');
    const clock = sinon.useFakeTimers();
    let waiting!: () => void;
    const ready = new Promise<void>((resolve) => {
      waiting = resolve;
    });
    sinon.stub(navigator, 'locks').value({
      request: (
        _key: string,
        _options: unknown,
        run: (lock: null) => Promise<unknown>
      ) => {
        waiting();
        return run(null);
      },
    });
    const read = sinon.stub().resolves('local');
    const result = tabPoll('kill-switch', read);
    await ready;
    await clock.tickAsync(1999);
    expect(read.callCount).to.equal(0);
    await clock.tickAsync(1);
    expect(await result).to.equal('local');
    expect(read.callCount).to.equal(1);
  });

  it('reads locally if cross-tab coordination is unavailable', async () => {
    localStorage.setItem('accessToken', 'sample-local');
    sinon.stub(navigator, 'locks').value(undefined);
    expect(await tabPoll('bypass', async () => 42)).to.equal(42);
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
