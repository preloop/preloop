import { expect } from '@open-wc/testing';
import {
  type ConsoleInboxItem,
  type InboxSource,
  canDecide,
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
});
