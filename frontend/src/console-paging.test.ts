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
