import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import { fetchWithAuth, type AuthFetchOptions } from '../api';
import { LOCATION_CHANGED } from '../router';
import { ActivityRefresh } from './activity-refresh';
import { MAX_READ_RETRIES, readRetryDelay } from './read-retry';

const refused = (headers: Record<string, string> = {}): Response =>
  new Response('{"detail":"The server is busy. Please retry shortly."}', {
    status: 503,
    headers: {
      'Retry-After': '2',
      'Preloop-Refusal': 'dashboard-read',
      ...headers,
    },
  });
const ok = (): Response => new Response('{"rows":[1]}', { status: 200 });

describe('retrying a refused dashboard read', () => {
  let clock: sinon.SinonFakeTimers;
  let fetchStub: sinon.SinonStub;
  const start = window.location.href;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'token');
    clock = sinon.useFakeTimers({
      now: Date.now(),
      toFake: ['setTimeout', 'clearTimeout', 'Date'],
    });
    sinon.stub(Math, 'random').returns(0.5);
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    history.replaceState(null, '', start);
    sinon.restore();
    clock.restore();
    localStorage.clear();
  });

  const leave = (): void => {
    history.replaceState(null, '', '/console/elsewhere');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
  };

  it('asks again after the wait and hands over the answer', async () => {
    fetchStub.onCall(0).resolves(refused());
    fetchStub.onCall(1).resolves(ok());
    const read = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(1999);
    expect(fetchStub.callCount, 'never sooner than Retry-After').to.equal(1);
    await clock.tickAsync(501);
    expect(await (await read).json()).to.eql({ rows: [1] });
    expect(fetchStub.callCount).to.equal(2);
  });

  it('gives up after a bounded number of retries', async () => {
    fetchStub.callsFake(async () => refused());
    const read = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(120_000);
    expect((await read).status).to.equal(503);
    expect(fetchStub.callCount).to.equal(1 + MAX_READ_RETRIES);
  });

  it('spreads the retries and refuses to wait too long', () => {
    expect(readRetryDelay('2', 0, () => 0)).to.equal(2000);
    expect(readRetryDelay('2', 0, () => 1)).to.equal(3000);
    expect(readRetryDelay('2', 3, () => 1)).to.equal(10_000);
    for (const value of [null, '', 'soon', '-1', '600'])
      expect(readRetryDelay(value, 0), String(value)).to.equal(null);
  });

  const once: [string, () => Response, AuthFetchOptions][] = [
    ['a write', refused, { method: 'POST' }],
    ['a delete', refused, { method: 'DELETE' }],
    [
      'another 503',
      () => new Response('', { status: 503, headers: { 'Retry-After': '1' } }),
      {},
    ],
    [
      'a refusal of another kind',
      () => refused({ 'Preloop-Refusal': 'other' }),
      {},
    ],
    ['a background check', refused, { poll: true }],
    ['a 403', () => new Response('{}', { status: 403 }), {}],
    ['a 500', () => new Response('', { status: 500 }), {}],
  ];
  for (const [name, answer, options] of once)
    it(`never repeats ${name}`, async () => {
      fetchStub.callsFake(async () => answer());
      const read = fetchWithAuth('/api/v1/flows', options);
      await clock.tickAsync(120_000);
      expect((await read).status).to.equal(answer().status);
      expect(fetchStub.callCount).to.equal(1);
    });

  it('adds nothing when a poll ticks while a read waits', async () => {
    fetchStub.callsFake(async () => refused());
    const first = fetchWithAuth('/api/v1/runner-notices', { passive: true });
    await clock.tickAsync(500);
    const joined = fetchWithAuth('/api/v1/runner-notices', { passive: true });
    // A poll with its own signal cannot join, so it settles for its answer.
    const apart = fetchWithAuth('/api/v1/runner-notices', {
      passive: true,
      signal: new AbortController().signal,
    });
    await clock.tickAsync(120_000);
    await Promise.all([first, joined, apart]);
    expect(fetchStub.callCount).to.equal(1 + MAX_READ_RETRIES + 1);
  });

  it('still retries a click while a background check settles', async () => {
    fetchStub.onCall(0).resolves(refused());
    fetchStub.onCall(1).resolves(refused());
    fetchStub.onCall(2).resolves(ok());
    const check = fetchWithAuth('/api/v1/flows', { poll: true });
    const click = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(5000);
    expect((await check).status).to.equal(503);
    expect((await click).status).to.equal(200);
  });

  it('holds activity back until the retried read settles', async () => {
    fetchStub.callsFake(async () => refused());
    let reads = 0;
    const load = (): void => {
      reads++;
      const settled = activity.begin();
      void fetchWithAuth('/api/v1/flows').then(settled);
    };
    const activity = new ActivityRefresh(load);
    load();
    // Longer than any gap between refreshes, but the read is still waiting.
    for (let second = 0; second < 6; second++) {
      activity.request();
      await clock.tickAsync(1000);
    }
    expect(reads).to.equal(1);
    activity.reset();
    leave();
  });

  it('stops when the page is left', async () => {
    fetchStub.callsFake(async () => refused());
    const read = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(100);
    leave();
    expect((await read).status).to.equal(503);
    await clock.tickAsync(120_000);
    expect(fetchStub.callCount).to.equal(1);
  });

  it('goes on for a page that joined the read', async () => {
    fetchStub.onCall(0).resolves(refused());
    fetchStub.onCall(1).resolves(ok());
    const left = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(100);
    history.replaceState(null, '', '/console/elsewhere');
    const joined = fetchWithAuth('/api/v1/flows');
    window.dispatchEvent(new CustomEvent(LOCATION_CHANGED));
    await clock.tickAsync(5000);
    expect((await joined).status).to.equal(200);
    await left;
  });

  it('goes on for the console frame', async () => {
    fetchStub.onCall(0).resolves(refused());
    fetchStub.onCall(1).resolves(ok());
    const read = fetchWithAuth('/api/v1/auth/users/me', { outlivesPage: true });
    await clock.tickAsync(100);
    leave();
    await clock.tickAsync(5000);
    expect((await read).status).to.equal(200);
  });

  it('stops at once when its owner aborts', async () => {
    fetchStub.callsFake(async () => refused());
    const owner = new AbortController();
    const read = fetchWithAuth('/api/v1/flows', { signal: owner.signal }).then(
      () => 'answered',
      (error: Error) => error.name
    );
    await clock.tickAsync(100);
    owner.abort();
    expect(await read).to.equal('AbortError');
    await clock.tickAsync(120_000);
    expect(fetchStub.callCount).to.equal(1);
  });

  it('stops when the person signs out, not when a token is renewed', async () => {
    fetchStub.onCall(0).resolves(refused());
    fetchStub.onCall(1).resolves(refused());
    fetchStub.onCall(2).resolves(ok());
    const read = fetchWithAuth('/api/v1/flows');
    await clock.tickAsync(100);
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    await clock.tickAsync(2500);
    expect(fetchStub.callCount).to.equal(2);
    localStorage.clear();
    window.dispatchEvent(new CustomEvent('auth-change'));
    expect((await read).status).to.equal(503);
    await clock.tickAsync(120_000);
    expect(fetchStub.callCount).to.equal(2);
  });
});
