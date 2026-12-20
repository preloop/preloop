import { expect } from '@open-wc/testing';
import {
  type ConsoleInboxItem,
  type InboxSource,
  canDecide,
  inboxFilters,
} from './console-inbox-item';
import { ConsolePager } from './console-paging';
import { ConsoleReadCache } from './console-read-cache';

const scope = {
  person: 'a',
  effectivePerson: 'b',
  account: 'team',
  scope: 'own',
  accessRevision: '2',
};
const items: ConsoleInboxItem[] = [
  {
    id: 'access:1',
    kind: 'access',
    scope,
    eligible: true,
    sortKey: [0, 120, 30, 'access:1'],
    evidence: { role: 'Member', toolSet: 'Reports', previewRevision: '4' },
    decisionRevision: '5',
  },
  {
    id: 'discoveries:1',
    kind: 'discoveries',
    scope,
    eligible: true,
    sortKey: [1, null, 60, 'discoveries:1'],
    evidence: { kind: 'skill', version: '1', devices: ['d1'], loaded: false },
    decisionRevision: '2',
  },
];

describe('Inbox source contract', () => {
  for (const item of items) {
    it(`keeps the ${item.kind} source projection and count bound to the eligible caller`, async () => {
      const source: InboxSource<unknown> = {
        page: async () => ({ items: [item], nextCursor: null }),
        count: async () => ({ matched: 1, total: 2 }),
      };
      const cache = new ConsoleReadCache(scope);
      const pager = new ConsolePager(
        cache,
        { resource: 'inbox', filters: { kind: item.kind } },
        source,
        () => {}
      );
      await pager.refresh();
      expect(pager.count).to.deep.equal({ matched: 1, total: 2 });
      expect(pager.rows).to.deep.equal([item]);
      expect(canDecide(item, scope)).to.be.true;
      expect(canDecide(item, { ...scope, effectivePerson: 'someone-else' })).to
        .be.false;
      expect(canDecide(item, { ...scope, accessRevision: '3' })).to.be.false;
      for (const change of [
        { eligible: false },
        { id: 'other' },
        { evidence: null },
        { decisionRevision: '' },
      ]) {
        expect(canDecide({ ...item, ...change }, scope)).to.be.false;
      }
      cache.dispose();
    });
  }

  it('keeps an exact price id as the search up to its own bound', () => {
    const alias = 'example/' + 'l'.repeat(255 - 'example/'.length);
    const at = (q: string) =>
      inboxFilters('/console/inbox', '?' + new URLSearchParams({ q })).q;
    expect(at('price:' + alias)).to.equal('price:' + alias);
    const unicode = 'price:' + '🚀'.repeat(255);
    expect(at(unicode)).to.equal(unicode);
    // Free text and anything longer keep the 200-character search.
    expect(at('x'.repeat(261))).to.have.length(200);
    expect(at('price:' + alias + 'x')).to.have.length(200);
  });
});

describe('Inbox badge counts decisions, not notices (#3355)', () => {
  it('publishes the decision count beside the waiting total', async () => {
    const { default: sinon } = await import('sinon');
    const item = await import('./console-inbox-item');
    localStorage.setItem('accessToken', 'test-only');
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          waiting: 91,
          decisions: 2,
          decided: 0,
          mine: 0,
          by_kind: { approvals: 2, discoveries: 89 },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      )
    );
    const events: InstanceType<typeof item.InboxCountEvent>[] = [];
    const listen = (event: Event) =>
      events.push(event as InstanceType<typeof item.InboxCountEvent>);
    window.addEventListener(item.INBOX_COUNT_EVENT, listen);
    try {
      item.resetInboxCountForTest();
      await item.refreshInboxCount();
      const last = events.at(-1)!;
      expect(last.detail).to.equal(91);
      expect(last.decisions).to.equal(2);
      expect(item.inboxDecisions()).to.equal(2);
      const settle = item.pendingDecision();
      expect(item.inboxDecisions()).to.equal(1);
      settle(true);
      expect(item.inboxDecisions()).to.equal(2);
    } finally {
      window.removeEventListener(item.INBOX_COUNT_EVENT, listen);
      fetch.restore();
      item.resetInboxCountForTest();
      localStorage.removeItem('accessToken');
    }
  });
});
