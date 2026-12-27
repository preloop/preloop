import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  ConsolePager,
  countLabel,
  type CursorPage,
  type ConsoleCount,
} from './console-paging';
import { ConsoleReadCache } from './console-read-cache';

describe('ConsolePager', () => {
  let cache: ConsoleReadCache;
  beforeEach(() => {
    cache = new ConsoleReadCache({
      person: 'a',
      effectivePerson: 'a',
      account: 'one',
      scope: 'own',
      accessRevision: '1',
    });
  });
  afterEach(() => cache.dispose());

  it('uses the server cursor, independently settles count, drops overlapping ids and restores cached pages', async () => {
    let counted!: (count: ConsoleCount) => void;
    const count = () =>
      new Promise<ConsoleCount>((resolve) => {
        counted = resolve;
      });
    const page = sinon
      .stub()
      .onFirstCall()
      .resolves({ items: [{ id: 'a' }], nextCursor: 'opaque' })
      .onSecondCall()
      .resolves({ items: [{ id: 'a' }, { id: 'b' }], nextCursor: null })
      .rejects(new Error('offline'));
    const query = { resource: 'agents', sort: 'owner,id' };
    const pager = new ConsolePager<{ id: string }>(
      cache,
      query,
      { page, count },
      () => {}
    );
    await pager.refresh();
    expect(pager.rows).to.deep.equal([{ id: 'a' }]);
    expect(pager.count).to.equal(undefined);
    expect(pager.countConfirmed).to.be.false;
    counted({ matched: 2, total: 30 });
    await waitUntil(() => !!pager.count);
    expect(pager.countConfirmed).to.be.true;
    const append = Promise.all([pager.loadMore(), pager.loadMore()]);
    expect(pager.loadingMore).to.be.true;
    await append;
    expect(pager.loadingMore).to.be.false;
    expect(page.args.map((args) => args.slice(0, 2))).to.deep.equal([
      [null, 50],
      ['opaque', 50],
    ]);
    pager.disconnect();
    const back = new ConsolePager<{ id: string }>(
      cache,
      query,
      { page, count },
      () => {}
    );
    const refresh = back.refresh();
    expect(back.loading).to.be.true;
    expect(back.loadingMore).to.be.false;
    expect(back.rows).to.deep.equal([{ id: 'a' }, { id: 'b' }]);
    expect(back.count?.total).to.equal(30);
    expect(back.countConfirmed).to.be.false;
    await refresh;
    expect(back.pageFailed).to.be.true;
    expect(back.staleSince).to.be.a('number');
    expect(back.rows).to.have.length(2);
    cache.dispose();
    expect(back.rows).to.be.empty;
    expect(back.count).to.equal(undefined);
  });

  it('keeps the snapshot on Back and retries the failed part only', async () => {
    const page = sinon
      .stub()
      .onFirstCall()
      .resolves({ items: [{ id: 'a' }], nextCursor: 'snapshot' })
      .onThirdCall()
      .rejects(new Error('offline'))
      .resolves({ items: [{ id: 'b' }], nextCursor: null });
    const count = sinon.stub().resolves({ matched: 2, total: 2 });
    const create = (): ConsolePager<{ id: string }> =>
      new ConsolePager(
        cache,
        { resource: 'sessions' },
        { page, count },
        () => {}
      );
    const pager = create();
    await pager.refresh();
    await pager.loadMore();
    pager.disconnect();
    const back = create();
    const revalidate = back.refresh(true);
    expect(back.loadingMore).to.be.false;
    await revalidate;
    expect(back.rows.map((row) => row.id)).to.deep.equal(['a', 'b']);
    expect(back.pageFailed).to.be.true;
    await back.retry();
    expect(back.pageFailed).to.be.false;
    expect(page.args.map(([cursor]) => cursor)).to.deep.equal([
      null,
      'snapshot',
      'snapshot',
      'snapshot',
    ]);
    count.onThirdCall().rejects(new Error('offline'));
    await back.refresh(true);
    await waitUntil(() => back.countFailed);
    await back.retry();
    expect(back.countFailed).to.be.false;
    expect(page.callCount).to.equal(5);
    expect(count.callCount).to.equal(4);
  });

  it('keeps a row somebody is reading in its place once it is gone', async () => {
    type Row = { id: string; state?: string };
    let items: Row[] = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
    const pager = new ConsolePager<Row>(
      cache,
      { resource: 'agents', sort: 'id' },
      {
        page: async () => ({ items, nextCursor: null }),
        count: async () => ({ total: 3, matched: 3 }) as ConsoleCount,
      },
      () => undefined
    );
    await pager.refresh();
    pager.keep = (row) => row.id === 'b';
    items = [{ id: 'a' }, { id: 'd' }];
    await pager.refresh();
    expect(pager.rows.map((row) => row.id)).to.deep.equal(['a', 'b', 'd']);
    expect(pager.isKept('b')).to.equal(true);
    expect(pager.isKept('a')).to.equal(false);
    pager.settleKept('b', { state: 'decided' });
    expect(pager.rows[1]).to.deep.equal({ id: 'b', state: 'decided' });
    // Nobody reads it any more.
    pager.keep = () => false;
    await pager.refresh();
    expect(pager.rows.map((row) => row.id)).to.deep.equal(['a', 'd']);
    pager.disconnect();
  });

  it('ignores a superseded generation and prevents a looping continuation', async () => {
    type Page = CursorPage<{ id: string }>;
    let finish!: (page: Page) => void;
    const page = sinon
      .stub()
      .onFirstCall()
      .returns(
        new Promise<Page>((resolve) => {
          finish = resolve;
        })
      )
      .resolves({ items: [{ id: 'new' }], nextCursor: 'stuck' });
    const pager = new ConsolePager(
      cache,
      { resource: 'runs' },
      { page, count: async () => ({ matched: 1, total: 1 }) },
      () => {}
    );
    const first = pager.refresh();
    await Promise.resolve();
    cache.invalidate('runs');
    await pager.refresh();
    finish({ items: [{ id: 'old' }], nextCursor: null });
    await first;
    await pager.loadMore();
    expect(pager.rows).to.deep.equal([{ id: 'new' }]);
    expect(pager.pageFailed).to.be.true;
  });

  describe('names ahead of slow columns', () => {
    type Row = { id: string; cost?: number };
    const query = { resource: 'models' };
    const setup = () => {
      const full = Promise.withResolvers<CursorPage<Row>>();
      const names = Promise.withResolvers<Row[]>();
      const page = sinon.stub().returns(full.promise);
      const preview = sinon.stub().returns(names.promise);
      const open = () =>
        new ConsolePager<Row>(cache, query, { page, preview }, () => {});
      return { full, names, page, preview, open };
    };

    it('shows the names, then the page in the same place', async () => {
      const { full, names, preview, open } = setup();
      const pager = open();
      const read = pager.refresh();
      expect(pager.ready).to.be.false;
      names.resolve([{ id: 'a' }, { id: 'b' }]);
      await waitUntil(() => pager.ready);
      expect(pager.partial).to.be.true;
      expect(pager.loading).to.be.true;
      expect(pager.rows.map((row) => row.id)).to.eql(['a', 'b']);
      expect(cache.peek({ ...query, cursor: null })).to.equal(undefined);
      full.resolve({
        items: [
          { id: 'a', cost: 1 },
          { id: 'b', cost: 2 },
        ],
        nextCursor: null,
      });
      await read;
      expect(pager.partial).to.be.false;
      expect(pager.rows.map((row) => row.cost)).to.eql([1, 2]);

      const again = open();
      void again.refresh();
      expect(again.rows).to.have.length(2);
      expect(preview.calledOnce, 'a repeat visit needs no preview').to.be.true;
    });

    it('never puts late names over the page', async () => {
      const { full, names, open } = setup();
      const pager = open();
      const read = pager.refresh();
      full.resolve({ items: [{ id: 'a', cost: 1 }], nextCursor: null });
      await read;
      names.resolve([{ id: 'a' }]);
      await names.promise;
      await Promise.resolve();
      expect(pager.partial).to.be.false;
      expect(pager.rows).to.eql([{ id: 'a', cost: 1 }]);
    });

    it('leaves a failed preview to the page', async () => {
      const { full, names, open } = setup();
      const pager = open();
      const read = pager.refresh();
      names.reject(new Error('offline'));
      full.resolve({ items: [{ id: 'a', cost: 1 }], nextCursor: null });
      await read;
      expect(pager.pageFailed).to.be.false;
      expect(pager.rows).to.have.length(1);
    });

    it('reports a failed page and keeps the names until Retry works', async () => {
      const { full, names, page, open } = setup();
      const pager = open();
      const read = pager.refresh();
      names.resolve([{ id: 'a' }]);
      await waitUntil(() => pager.partial);
      full.reject(new Error('offline'));
      await read.catch(() => {});
      expect(pager.pageFailed).to.be.true;
      expect(pager.rows).to.have.length(1);
      page.resolves({ items: [{ id: 'a', cost: 1 }], nextCursor: null });
      await pager.retry();
      expect(pager.pageFailed).to.be.false;
      expect(pager.partial).to.be.false;
    });

    it('drops the names with the scope', async () => {
      const { names, open } = setup();
      const pager = open();
      void pager.refresh().catch(() => {});
      names.resolve([{ id: 'a' }]);
      await waitUntil(() => pager.partial);
      cache.dispose();
      expect(pager.rows).to.eql([]);
      expect(pager.ready).to.be.false;
    });
  });

  describe('when something changed elsewhere', () => {
    type Row = { id: string; state?: string };
    const query = { resource: 'agents' };
    const pages = (...states: string[]) => {
      const page = sinon.stub();
      states.forEach((state, i) =>
        page
          .onCall(i)
          .resolves({ items: [{ id: 'a', state }], nextCursor: null })
      );
      return page;
    };

    it('lets a first read finish, then reads what changed meanwhile', async () => {
      const first = Promise.withResolvers<CursorPage<Row>>();
      const page = sinon.stub().returns(first.promise);
      page
        .onSecondCall()
        .resolves({ items: [{ id: 'a', state: 'new' }], nextCursor: null });
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      const read = pager.refresh();
      await waitUntil(() => page.called);
      const signal: AbortSignal = page.firstCall.args[2];
      const live = pager.revalidate();
      expect(signal.aborted).to.be.false;
      expect(page.calledOnce).to.be.true;
      first.resolve({ items: [{ id: 'a' }], nextCursor: null });
      await Promise.all([read, live]);
      expect(page.calledTwice).to.be.true;
      expect(pager.rows.map((row) => row.state)).to.deep.equal(['new']);
    });

    it('re-reads after Load more, whichever of the two came first', async () => {
      const slow = Promise.withResolvers<CursorPage<Row>>();
      let state = 'one';
      let hold = true;
      const page = sinon.spy(async (cursor: string | null) => {
        if (!cursor) return { items: [{ id: 'a', state }], nextCursor: 'next' };
        if (hold) return slow.promise;
        return { items: [{ id: 'b', state }], nextCursor: null };
      });
      const count = sinon.stub().resolves({ matched: 2, total: 2 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      const more = pager.loadMore();
      state = 'two';
      const live = pager.revalidate();
      hold = false;
      slow.resolve({ items: [{ id: 'b', state: 'one' }], nextCursor: null });
      await Promise.all([more, live]);
      expect(pager.rows.map((row) => row.state)).to.deep.equal(['two', 'two']);

      await pager.refresh();
      state = 'three';
      const passive = pager.revalidate();
      await pager.retry();
      await passive;
      expect(pager.rows.map((row) => row.state)).to.deep.equal([
        'three',
        'three',
      ]);
    });

    it('reads again every time it is asked', async () => {
      let state = 'one';
      const page = sinon.spy(async () => ({
        items: [{ id: 'a', state }],
        nextCursor: null,
      }));
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      for (state of ['two', 'three', 'four']) {
        await pager.revalidate();
        expect(pager.rows.map((row) => row.state)).to.deep.equal([state]);
      }
    });

    it('re-reads the rows without the count, and the count when asked', async () => {
      const page = pages('one', 'two', 'three');
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      await waitUntil(() => pager.countConfirmed);
      await Promise.all([pager.revalidate(), pager.revalidate()]);
      expect(pager.rows[0].state).to.equal('two');
      expect(count.calledOnce).to.be.true;
      const again = pager.revalidate(true);
      expect(pager.countConfirmed, 'the total stays up').to.be.true;
      await again;
      expect(pager.rows[0].state).to.equal('three');
      expect(count.calledTwice).to.be.true;
    });

    it('drops a passive answer once the person asks for a read', async () => {
      const slow = Promise.withResolvers<CursorPage<Row>>();
      const page = sinon.stub();
      page
        .onCall(0)
        .resolves({ items: [{ id: 'a', state: 'one' }], nextCursor: null });
      page.onCall(1).returns(slow.promise);
      page.resolves({ items: [{ id: 'a', state: 'asked' }], nextCursor: null });
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      const live = pager.revalidate();
      await waitUntil(() => page.calledTwice);
      cache.invalidate('agents');
      await pager.refresh();
      slow.resolve({ items: [{ id: 'a', state: 'late' }], nextCursor: null });
      await live;
      expect(pager.rows[0].state).to.equal('asked');
    });

    it('keeps the rows on screen when a passive read fails', async () => {
      const page = pages('one');
      page.onCall(1).rejects(new Error('offline'));
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      await pager.revalidate();
      expect(pager.rows[0].state).to.equal('one');
      expect(pager.pageFailed).to.be.true;
    });

    it('shows a change a message describes without a read', async () => {
      const page = pages('one');
      const count = sinon.stub().resolves({ matched: 1, total: 1 });
      const changed = sinon.spy();
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        changed
      );
      await pager.refresh();
      const before = pager.rows;
      changed.resetHistory();
      expect(pager.patch('a', (row) => (row.state = 'live'))).to.be.true;
      expect(pager.patch('other', () => {})).to.be.false;
      expect(pager.rows).not.to.equal(before);
      expect(pager.rows[0].state).to.equal('live');
      expect(changed.calledOnce).to.be.true;
      expect(page.calledOnce).to.be.true;
    });

    it('renews the loaded rows where they stand and counts new ones', async () => {
      const row = (id: string, state = 'old'): Row => ({ id, state });
      const page = sinon.stub();
      page.onCall(0).resolves({ items: [row('a'), row('b')], nextCursor: 'x' });
      const count = sinon.stub().resolves({ matched: 9, total: 9 });
      const pager = new ConsolePager<Row>(
        cache,
        query,
        { page, count },
        () => {}
      );
      await pager.refresh();
      const kept = [...pager.rows];
      page.onCall(1).resolves({
        items: [row('new', 'new'), row('b', 'moved')],
        nextCursor: 'y',
      });
      page
        .onCall(2)
        .resolves({ items: [row('a', 'read'), row('c')], nextCursor: 'z' });
      expect(await pager.renew()).to.equal(1);
      expect(pager.rows.map((r) => r.id + r.state)).to.deep.equal([
        'aread',
        'bmoved',
      ]);
      expect(pager.rows[0]).to.equal(kept[0]);
      // Every loaded row was found, so the third page is not read.
      expect(page.callCount).to.equal(3);
      page.onCall(3).rejects(new Error('offline'));
      expect(await pager.renew()).to.equal(undefined);
      expect(pager.pageFailed).to.be.false;
      expect(pager.rows[0].state).to.equal('read');
    });
  });

  for (const whole of [true, false])
    it(`asks for a count only when the page does not state it: ${whole}`, async () => {
      const page = sinon
        .stub()
        .resolves({ items: [{ id: 'a' }], nextCursor: whole ? null : 'more' });
      const count = sinon.stub().resolves({ matched: 9, total: 9 });
      const pager = new ConsolePager<{ id: string }>(
        cache,
        { resource: 'agents' },
        {
          page,
          count,
          counted: (loaded) =>
            loaded.at(-1)?.nextCursor === null
              ? { matched: 1, total: 1 }
              : undefined,
        },
        () => {}
      );
      await pager.refresh();
      await waitUntil(() => pager.countConfirmed);
      expect(pager.count?.total).to.equal(whole ? 1 : 9);
      expect(count.called).to.equal(!whole);
    });
});

describe('countLabel', () => {
  it('reads an exact count as before', () => {
    expect(countLabel({ matched: 1234, total: 1234 })).to.equal(
      '1,234 results'
    );
    expect(countLabel({ matched: 45, total: 1234 })).to.equal(
      '45 of 1,234 results'
    );
  });

  it('says "more than" where the server stopped counting', () => {
    expect(
      countLabel({
        matched: 10000,
        total: 10000,
        matched_more: true,
        total_more: true,
      })
    ).to.equal('More than 10,000 results');
    expect(
      countLabel({ matched: 45, total: 10000, total_more: true })
    ).to.equal('45 of more than 10,000 results');
    expect(
      countLabel({ matched: 10000, total: 10000, total_more: true })
    ).to.equal('10,000 of more than 10,000 results');
  });
});
