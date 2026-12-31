import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { memberToken } from './test-helpers/member-token';
import { fetchWithAuth, invalidateApiCaches } from './api';
import {
  aheadOfVisit,
  ConsoleReadCache,
  SectionRefused,
  type ConsoleScope,
} from './console-read-cache';

const scope: ConsoleScope = {
  person: 'operator',
  effectivePerson: 'member',
  account: 'a',
  scope: 'team',
  accessRevision: '1',
};

describe('ConsoleReadCache', () => {
  let cache: ConsoleReadCache;
  beforeEach(() => {
    cache = new ConsoleReadCache(scope, 2);
  });
  afterEach(() => {
    cache.dispose();
    sinon.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  it('coalesces reads, returns the previous value synchronously and retains its age on failure', async () => {
    const load = sinon.stub().resolves('first');
    const key = {
      resource: 'rows',
      filters: { state: 'open', kind: 'access' },
    };
    const first = cache.read(key, load);
    expect(first.hit).to.equal(undefined);
    expect(
      cache.read({ ...key, filters: { kind: 'access', state: 'open' } }, load)
        .refresh
    ).to.equal(first.refresh);
    await first.refresh;
    expect(load.calledOnce).to.equal(true);
    const second = cache.read(key, async () => {
      throw new Error('offline');
    });
    expect(second.hit?.value).to.equal('first');
    await second.refresh.catch(() => undefined);
    expect(cache.peek(key)).to.deep.equal(second.hit);
    await cache.read(key, async () => 'new').refresh;
    expect(cache.peek(key)?.value).to.equal('new');
  });

  it('separates every identity and predicate axis and evicts the least recently used entry', async () => {
    const key = { resource: 'agents' };
    await cache.read(key, async () => 1).refresh;
    for (const field of Object.keys(scope)) {
      const other = new ConsoleReadCache({ ...scope, [field]: 'other' });
      expect(other.peek(key), field).to.equal(undefined);
      other.dispose();
    }
    for (const change of [
      { filters: { kind: 'access' } },
      { sort: 'name' },
      { cursor: 'abc' },
      { range: '30d' },
      { resource: 'count' },
    ]) {
      expect(cache.peek({ ...key, ...change })).to.equal(undefined);
    }
    await cache.read({ resource: 'count' }, async () => 2).refresh;
    cache.peek(key);
    await cache.read({ resource: 'home' }, async () => 3).refresh;
    expect(cache.peek({ resource: 'count' })).to.equal(undefined);
    expect(cache.peek(key)?.value).to.equal(1);
  });

  it('invalidates a selected list and its counts without flushing other reads', async () => {
    for (const resource of ['runs', 'runs.count'])
      await cache.read({ resource }, async () => 1).refresh;
    cache.invalidateList('run');
    expect(cache.peek({ resource: 'runs' })?.value).to.equal(1);
    cache.invalidateList('runs');
    expect(cache.peek({ resource: 'runs' })).to.be.undefined;
    expect(cache.peek({ resource: 'runs.count' })).to.be.undefined;
    await cache.read({ resource: 'runs-other' }, async () => 2).refresh;
    cache.invalidateList('runs');
    expect(cache.peek({ resource: 'runs-other' })?.value).to.equal(2);
  });

  it('aborts invalidated reads and rejects late results, even late denials', async () => {
    const key = { resource: 'flows' };
    let finish!: (n: number) => void;
    let signal!: AbortSignal;
    const slow = cache.read(key, (s) => {
      signal = s;
      return new Promise<number>((resolve) => {
        finish = resolve;
      });
    });
    await Promise.resolve();
    cache.invalidate('flows', 'flows.count', 'home');
    expect(signal.aborted).to.equal(true);
    await cache.read(key, async () => 2).refresh;
    finish(1);
    expect((await slow.refresh.catch((e) => e)).name).to.equal('AbortError');
    expect(cache.peek(key)?.value).to.equal(2);
    const denied = cache.read(key, async () => {
      throw { status: 403 };
    });
    cache.invalidate('flows');
    await denied.refresh.catch(() => undefined);
    expect(cache.disposed).to.equal(false);
  });

  it('only cancels a shared request when the last observer leaves', async () => {
    const first = new AbortController();
    const second = new AbortController();
    let signal!: AbortSignal;
    let finish!: (value: string) => void;
    const load = (s: AbortSignal): Promise<string> => {
      signal = s;
      return new Promise((resolve) => {
        finish = resolve;
      });
    };
    const key = { resource: 'flows' };
    const pending = cache.read(key, load, first.signal);
    expect(cache.read(key, load, second.signal).refresh).to.equal(
      pending.refresh
    );
    await Promise.resolve();
    first.abort();
    expect(signal.aborted).to.be.false;
    second.abort();
    expect(signal.aborted).to.be.true;
    const replacement = cache.read(key, async () => 'current');
    finish('old');
    await replacement.refresh;
    expect((await pending.refresh.catch((e) => e)).name).to.equal('AbortError');
    expect(cache.peek(key)?.value).to.equal('current');
  });

  it('forgets a refused optional section and keeps the scope', async () => {
    const key = { resource: 'summary' };
    const other = { resource: 'rows' };
    await cache.read(key, async () => 'before').refresh;
    await cache.read(other, async () => 'kept').refresh;
    const reset = sinon.spy();
    cache.onDispose(reset);
    const refused = cache.read(key, async () => {
      throw new SectionRefused('Section refused');
    });
    expect(refused.hit?.value).to.equal('before');
    const error = await refused.refresh.catch((e) => e);
    expect(error).to.be.instanceOf(SectionRefused);
    expect(reset.called).to.equal(false);
    expect(cache.peek(key)).to.equal(undefined);
    expect(cache.read(key, async () => 'after').hit).to.equal(undefined);
    expect(cache.peek(other)?.value).to.equal('kept');
  });

  for (const reason of [401, 403, 'logout']) {
    it(`purges subscriptions, pending reads and displayed values on ${reason}`, async () => {
      const key = { resource: 'people' };
      await cache.read(key, async () => 1).refresh;
      const reset = sinon.spy();
      cache.onDispose(reset);
      if (reason === 'logout') {
        invalidateApiCaches();
        window.dispatchEvent(new CustomEvent('auth-change'));
      } else
        await cache
          .read(key, async () => {
            throw { status: reason };
          })
          .refresh.catch(() => undefined);
      expect(reset.calledOnce).to.equal(true);
      expect(cache.peek(key)).to.equal(undefined);
      expect(() => cache.read(key, async () => 2)).to.throw();
    });
  }

  it('gives a page that joins a refused read ahead its own refusal', async () => {
    const refusal = Object.assign(new Error('denied'), { status: 403 });
    const query = { resource: 'people' };
    let refuse!: () => void;
    const ahead = cache.read(
      query,
      aheadOfVisit(
        () => new Promise((_, reject) => (refuse = () => reject(refusal)))
      )
    ).refresh;
    ahead.catch(() => {});
    await Promise.resolve();
    const load = sinon.stub().rejects(refusal);
    const page = cache.read(query, load).refresh;
    refuse();
    expect(await page.catch((error) => error)).to.equal(refusal);
    expect(load.calledOnce, 'its own loader handles the refusal').to.be.true;
    expect(cache.disposed).to.be.true;
  });

  it('keeps the scope when nobody joined a refused read ahead', async () => {
    const refusal = Object.assign(new Error('denied'), { status: 403 });
    const read = cache.read(
      { resource: 'people' },
      aheadOfVisit(() => Promise.reject(refusal))
    ).refresh;
    expect(await read.catch((error) => error)).to.be.instanceOf(SectionRefused);
    expect(cache.disposed).to.be.false;
  });

  it('lets a 401 read and its siblings finish through the real token refresh', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    localStorage.setItem('refreshToken', 'refresh');
    let releaseSibling!: () => void;
    const sibling = new Promise<void>((resolve) => (releaseSibling = resolve));
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input, init) => {
        const url = String(input);
        const auth = new Headers(init?.headers).get('Authorization');
        if (url.endsWith('/auth/refresh'))
          return new Response(
            JSON.stringify({
              access_token: memberToken(2),
              refresh_token: 'next',
            }),
            { status: 200 }
          );
        if (url.includes('/sibling')) {
          await sibling;
          return new Response('"sibling"', { status: 200 });
        }
        if (auth === 'Bearer ' + memberToken(1))
          return new Response('', { status: 401 });
        return new Response('"flows"', { status: 200 });
      });
    const reset = sinon.spy();
    cache.onDispose(reset);
    const other = cache.read({ resource: 'sibling' }, async (signal) =>
      (await fetchWithAuth('/api/v1/sibling', { signal })).json()
    );
    const flows = cache.read({ resource: 'flows' }, async (signal) => {
      const response = await fetchWithAuth('/api/v1/flows/summary', { signal });
      if (!response.ok) throw { status: response.status };
      return response.json();
    });
    expect(await flows.refresh).to.equal('flows');
    releaseSibling();
    expect(await other.refresh).to.equal('sibling');
    expect(reset.called).to.equal(false);
    expect(cache.peek({ resource: 'flows' })?.value).to.equal('flows');
    expect(
      fetchStub.args.some(([url]) => String(url).endsWith('/auth/refresh'))
    ).to.equal(true);
  });

  it('still aborts pending reads on an explicit invalidation', async () => {
    let seen!: AbortSignal;
    const pending = cache.read(
      { resource: 'flows' },
      (signal) =>
        new Promise((_, reject) => {
          seen = signal;
          signal.addEventListener('abort', () => reject(signal.reason));
        })
    );
    await Promise.resolve();
    await Promise.resolve();
    cache.invalidate('flows');
    expect(seen.aborted).to.equal(true);
    expect((await pending.refresh.catch((e) => e)).name).to.equal('AbortError');
  });

  it('keeps the cache bound across a token refresh and drops saved reads', async () => {
    const key = { resource: 'flows' };
    await cache.read(key, async () => 1).refresh;
    const reset = sinon.spy();
    cache.onDispose(reset);
    invalidateApiCaches();
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    expect(reset.called).to.equal(false);
    const next = cache.read(key, async () => 2);
    await next.refresh;
    expect(cache.peek(key)?.value).to.equal(2);
  });

  it('expires saved values without aborting the read in flight', async () => {
    const key = { resource: 'rows' };
    await cache.read(key, async () => 'saved').refresh;
    expect(cache.fresh(key, 30_000)).to.equal('saved');
    const held = Promise.withResolvers<string>();
    let signal!: AbortSignal;
    const { refresh } = cache.read(key, (s) => {
      signal = s;
      return held.promise;
    });
    await Promise.resolve();
    cache.expire('rows');
    expect(signal.aborted).to.equal(false);
    expect(cache.peek(key)).to.equal(undefined);
    held.resolve('late');
    expect(await refresh).to.equal('late');
    // The read began before the change: it may show what is withheld now.
    expect(cache.peek(key)).to.equal(undefined);
    expect(cache.fresh(key, 30_000)).to.equal(undefined);
    await cache.read(key, async () => 'new').refresh;
    expect(cache.fresh(key, 30_000)).to.equal('new');
    expect(cache.fresh(key, 0)).to.equal(undefined);
    cache.expire('rows');
    expect(cache.peek(key)).to.equal(undefined);
  });

  describe('a read begun for a part that mounts later', () => {
    const key = { resource: 'case' };
    const live = sinon.spy(async () => 'asked again');
    beforeEach(() => live.resetHistory());

    it('shares pending and saved answers without consuming the page read', async () => {
      const held = Promise.withResolvers<string>();
      const begun = cache.begin(key, () => held.promise);
      const joined = cache.joinBegun(key);
      expect(joined).to.equal(begun);
      held.resolve('early');
      expect(await joined).to.equal('early');
      expect(await cache.joinBegun(key)).to.equal('early');
      expect(await cache.read(key, live).refresh).to.equal('early');
      expect(cache.joinBegun(key)).to.equal(undefined);
      expect(live.called).to.equal(false);
    });

    it('ignores outdated, expired and disposed reads and honors cancellation', async () => {
      const held = Promise.withResolvers<string>();
      const begun = cache.begin(key, () => held.promise);
      cache.expire('case');
      expect(cache.joinBegun(key)).to.equal(undefined);
      held.resolve('early');
      await begun;
      await cache.begin(key, async () => 'saved');
      const controller = new AbortController();
      controller.abort();
      expect(() => cache.joinBegun(key, controller.signal)).to.throw();
      const now = Date.now();
      sinon.stub(Date, 'now').returns(now + 6_000);
      expect(cache.joinBegun(key)).to.equal(undefined);
      await cache.begin(key, async () => 'new');
      cache.dispose();
      expect(cache.joinBegun(key)).to.equal(undefined);
    });

    it('is joined while it runs', async () => {
      const held = Promise.withResolvers<string>();
      void cache.begin(key, () => held.promise);
      const { hit, refresh } = cache.read(key, live);
      expect(hit).to.equal(undefined);
      held.resolve('early');
      expect(await refresh).to.equal('early');
      expect(live.called).to.equal(false);
    });

    it('answers the first reader once, then reads again', async () => {
      await cache.begin(key, async () => 'early');
      expect(await cache.read(key, live).refresh).to.equal('early');
      expect(live.called).to.equal(false);
      const next = cache.read(key, live);
      expect(next.hit?.value).to.equal('early');
      expect(await next.refresh).to.equal('asked again');
    });

    it('never stands for a change, a refusal or a later visit', async () => {
      const ask = async () => cache.read(key, live).refresh;
      await cache.begin(key, async () => 'early');
      cache.invalidate('case');
      expect(await ask()).to.equal('asked again');

      const held = Promise.withResolvers<string>();
      const begun = cache.begin(key, () => held.promise);
      await Promise.resolve();
      cache.expire('case');
      held.resolve('early');
      await begun;
      expect(await ask()).to.equal('asked again');

      await cache
        .begin(key, () => Promise.reject(new Error('failed')))!
        .catch(() => undefined);
      expect(await ask()).to.equal('asked again');

      await cache.begin(key, async () => 'early');
      const now = Date.now();
      sinon.stub(Date, 'now').returns(now + 6_000);
      expect(await ask()).to.equal('asked again');
    });

    it('does nothing for a scope that has ended', () => {
      cache.dispose();
      expect(cache.begin(key, live)).to.equal(undefined);
      expect(live.called).to.equal(false);
    });
  });
});
