import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  ConsolePager,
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
    counted({ matched: 2, total: 30 });
    await waitUntil(() => !!pager.count);
    await Promise.all([pager.loadMore(), pager.loadMore()]);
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
    expect(back.rows).to.deep.equal([{ id: 'a' }, { id: 'b' }]);
    expect(back.count?.total).to.equal(30);
    await refresh;
    expect(back.pageFailed).to.be.true;
    expect(back.staleSince).to.be.a('number');
    expect(back.rows).to.have.length(2);
    cache.dispose();
    expect(back.rows).to.be.empty;
    expect(back.count).to.equal(undefined);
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
